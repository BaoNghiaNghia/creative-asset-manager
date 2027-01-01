import {useEffect, useRef, useState} from "react";
import {createPortal} from "react-dom";
import {spyFetch, type GarmentCode, type PrintStatus} from "./api";
import "./PrintReview.css";

const labels: Record<string,string> = {front:"Mặt trước", back:"Mặt lưng", left_chest:"Ngực trái",
  right_chest:"Ngực phải", left_sleeve:"Tay trái", right_sleeve:"Tay phải"};
const label = (side:string) => labels[side] || "Chưa rõ vị trí";
const reasons: Record<string,string> = {
  source_changed:"Nguồn đã thay đổi. Cần kiểm tra lại bộ thiết kế.",
  multiple_positions:"Chờ chốt vị trí. Chỉ chọn các hình đã xác nhận in trên cùng một áo.",
  multiple_variants:"Có nhiều file cùng vị trí. Kiểm tra đúng biến thể và màu mực của Main.",
  compare_main:"Cần đối chiếu từng dòng chữ trên Main với file thiết kế.",
  check_position:"Xác nhận lại vị trí in vì thông tin lúc tách chưa rõ.",
  ink_visibility:"Hình có thể bị cắt hoặc thiếu tương phản.",
  stale_review:"Bộ ảnh đã thay đổi sau lần duyệt trước.",
};
type View = {id:string; position:string; group:string|null; set:string|null; variant:number;
  primary:boolean; thumbnail:string; original:string};
type Review = PrintStatus & {views:View[]; main:string; pack:string; selected:string[];
  version:string; shade:string|null; photos:Record<string,string>};
type Photo = {url:string; sha:string; ext:string};

async function fileProof(file: File) {
  if (!["image/png","image/jpeg","image/webp"].includes(file.type) || file.size > 12*1024*1024)
    throw new Error("Chọn ảnh PNG, JPG hoặc WebP tối đa 12 MB.");
  const bitmap = await createImageBitmap(file);
  const valid = bitmap.width === bitmap.height && bitmap.width >= 600 && bitmap.width <= 8192;
  bitmap.close();
  if (!valid) throw new Error("Cần ảnh vuông từ 600 đến 8.192 px.");
  const hash = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(hash), x=>x.toString(16).padStart(2,"0")).join("");
}

function ReviewDialog({listing,code,manage,close,changed}:{
  listing:string;code:GarmentCode;manage:boolean;close:()=>void;changed:()=>void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const urls = useRef(new Set<string>());
  const [review,setReview] = useState<Review>();
  const [ids,setIds] = useState<string[]>([]);
  const [photos,setPhotos] = useState<Record<string,Photo>>({});
  const [loaded,setLoaded] = useState<string[]>([]);
  const [checked,setChecked] = useState(false);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [dark,setDark] = useState(false);
  const path = "/listings/"+encodeURIComponent(listing)+"/print-review/"+code;
  useEffect(()=>{
    const node=dialog.current!;
    const links=urls.current;
    node.showModal();
    const abort = new AbortController();
    spyFetch<Review>(path,{signal:abort.signal}).then(data=>{
      if (!abort.signal.aborted) {setReview(data);setIds(data.selected);}
    }).catch(()=>{if(!abort.signal.aborted)setError("Không tải được bản hiện tại. Đóng và mở lại để kiểm tra.");});
    return ()=>{abort.abort();node.close();links.forEach(u=>URL.revokeObjectURL(u));links.clear();};
  },[path]);
  const chosen = review?.views.filter(v=>ids.includes(v.id)) ?? [];
  const primary = chosen.find(v=>v.primary);
  const required = (chosen.length>1 || review?.placement==="back") ?
    ["front",...["back","left_sleeve","right_sleeve"].filter(s=>chosen.some(v=>v.position===s))] : [];
  const hashes=required.map(s=>photos[s]?.sha);
  const complete = hashes.every(Boolean) && new Set(hashes).size===hashes.length;
  const visible = loaded.includes("main") && chosen.every(v=>loaded.includes("design-"+v.id));
  const onLoad=(k:string)=>()=>setLoaded(prev=>prev.includes(k)?prev:[...prev,k]);
  const choose=async (side:string,file?:File)=>{
    if(!file)return;
    setBusy(true);setError("");setChecked(false);
    if(photos[side]) {
      URL.revokeObjectURL(photos[side].url);
      urls.current.delete(photos[side].url);
      setPhotos(prev=>{const next={...prev}; delete next[side];return next;});
    }
    try {
      const sha=await fileProof(file);
      if(!dialog.current)return;
      const url=URL.createObjectURL(file);
      urls.current.add(url);
      const ext=file.type==="image/jpeg"?"jpg":file.type.split("/")[1];
      setPhotos(prev=>({...prev,[side]:{url,sha,ext}}));
    } catch(e) {setError(e instanceof Error?e.message:"Không đọc được ảnh.");}
    finally {setBusy(false);}
  };
  const save=async(choice:"confirm"|"hold")=>{
    if(!review||busy||!manage)return;
    setBusy(true);setError("");
    try {
      await spyFetch(path,{method:"POST",body:JSON.stringify({version:review.version,choice,
        checked:choice==="confirm"&&checked,positions:choice==="hold"?[]:ids,
        photos:choice==="hold"?{}:Object.fromEntries(required.map(s=>[s,photos[s].sha]))})});
      close();changed();
    } catch {setError("Chưa lưu được. Kiểm tra phiên bản ảnh, vị trí và quyền duyệt rồi mở lại.");}
    finally {setBusy(false);}
  };
  const mainUrl = review ? "/api/v1/etsy-spy/listing-images/"+encodeURIComponent(review.pack)+
    "/1/original?v="+review.main.slice(0,12) : "";
  return createPortal(<dialog className="print-check" ref={dialog} aria-label="Đối chiếu hình in"
    onCancel={e=>{e.preventDefault();if(!busy)close();}}>
    <header><strong>Đối chiếu hình in · {code}</strong>
      <button type="button" disabled={busy} onClick={close}>Đóng</button></header>
    {!review&&!error&&<p role="status">Đang tải thiết kế…</p>}
    {review&&<>
      <p>{listing} · {label(review.placement)}{review.shade?" · "+review.shade:""} · {
        review.state==="hold"?"Đang tạm giữ":review.ready?"Đã kiểm tra":"Chờ kiểm tra"}</p>
      {!review.ready&&review.reasons.length>0&&<p className="print-hint">{review.reasons.map(r=>reasons[r]).join(" ")}</p>}
      <button type="button" aria-pressed={dark} onClick={()=>setDark(!dark)}>Đổi nền xem mực</button>
      <div className="print-views" data-dark={dark}>
        <figure><a href={mainUrl} target="_blank" rel="noreferrer">
          <img src={mainUrl} onLoad={onLoad("main")} alt="Ảnh Main" onError={()=>setError("Không tải được Main.")}/></a>
          <figcaption>Main · {label(review.placement)}</figcaption></figure>
        {[...review.views].sort((a,b)=>Number(b.primary)-Number(a.primary)).map(v=>{
          const selected=ids.includes(v.id);
          const incompatible=!v.primary && (!labels[v.position] || !primary || !labels[primary.position] ||
            primary.group!==v.group || primary.set!==v.set || (!v.group&&primary.variant!==v.variant) || chosen.some(x=>x.id!==v.id&&x.position===v.position));
          return <figure key={v.id}><a href={v.original} target="_blank" rel="noreferrer">
            <img src={v.original} alt={label(v.position)} onLoad={onLoad("design-"+v.id)}
              onError={()=>setError("Không tải được một file thiết kế.")}/></a>
            <figcaption><label><input type="checkbox" checked={selected}
              disabled={!manage||busy||v.primary||incompatible}
              onChange={()=>{setIds(selected?ids.filter(id=>id!==v.id):[...ids,v.id]);
                urls.current.forEach(url=>URL.revokeObjectURL(url));urls.current.clear();
                setChecked(false);setPhotos({});setError("");}}/>
              {label(v.position)} {v.group||""} · V{v.variant}{v.primary?" · Main":""}</label></figcaption>
          </figure>;
        })}
      </div>
      {review.views.length>0&&<p>Đã chọn {chosen.length} file cho áo bán. Bấm ảnh để xem kích thước gốc.</p>}
      {review.count>1&&<p className="print-hint">Bộ ảnh nội bộ chỉ thể hiện {label(review.placement).toLowerCase()}.
        Kiểm tra kích thước logo ngực, bên tay của người mặc và dòng chữ nhỏ hoặc cong. Nếu chưa rõ, hãy tạm giữ.</p>}
      {required.length>0&&<section>
        <strong>Ảnh thật theo thứ tự đăng · cùng phôi và màu</strong>
        <p>Chỉ in lưng thì dùng ảnh mặt trước trơn. CAM lưu mã đối chiếu của ảnh, file thật vẫn ở máy bạn. Bộ này cần đăng ảnh riêng.</p>
        {required.map((side,i)=><label className="print-proof" key={side}>
          <b>{i+1}. {label(side)}</b>
          {photos[side]&&<img src={photos[side].url} alt={"Ảnh thật "+label(side)}/>}
          <span>{photos[side]&&<a href={photos[side].url}
            download={[listing,code,review.pack.slice(0,10),i+1,side,photos[side].sha.slice(0,10)].join("-")+"."+photos[side].ext}>
            Lưu ảnh theo phiên bản</a>}
          {review.photos[side]&&<small>Đã ghi nhận {review.photos[side].slice(0,10)} · Chọn lại nếu duyệt mới</small>}
          {manage&&<input type="file" disabled={busy} accept="image/png,image/jpeg,image/webp"
            onChange={e=>{void choose(side,e.target.files?.[0]);e.target.value="";}}/>}</span>
        </label>)}
        {hashes.every(Boolean)&&!complete&&<p role="alert">Các mặt cần ảnh khác nhau.</p>}
      </section>}
      {manage&&<label className="print-agree"><input type="checkbox" checked={checked}
        disabled={!primary||busy||!complete||!visible} onChange={e=>setChecked(e.target.checked)}/>
        Tôi đã đối chiếu với xưởng và chọn đủ các vị trí bán, kiểm tra chữ, hình, kích thước, màu và nhãn cổ.
        {required.length>0&&" Ảnh thật cùng phôi và màu, mặt trước trên nền trắng, không ghép ảnh."}</label>}
    </>}
    {error&&<p role="alert">{error}</p>}
    {manage&&review&&<footer>
      <button type="button" disabled={busy} onClick={()=>void save("hold")}>Tạm giữ bộ ảnh</button>
      <button type="button" disabled={busy||!checked||!primary||!visible||!complete}
        onClick={()=>void save("confirm")}>Xác nhận bản bán</button>
    </footer>}
  </dialog>,document.body);
}

export function PrintReview({status,listing,code,manage,changed,start}:{
  status:PrintStatus;listing:string;code:GarmentCode;manage:boolean;changed:()=>void;start:()=>void;
}) {
  const [open,setOpen]=useState(false);
  const trigger=useRef<HTMLButtonElement>(null);
  const title=status.state==="hold"?"Tạm giữ":status.ready?"Đã duyệt":"Cần duyệt";
  return <>
    <button className="print-trigger" data-ready={status.ready} type="button" ref={trigger}
      aria-haspopup="dialog" title={title+" · "+label(status.placement)+" · Đối chiếu hình in"}
      aria-label={"Đối chiếu hình in "+code+" · "+title}
      onClick={()=>{start();setOpen(true);}}>
      {status.ready?"✓ ":status.state==="hold"?"! ":""}{status.state==="hold"?"Tạm giữ":status.count>1?
        (status.ready?status.selectedCount:1)+"/"+status.count+" vị trí":status.ready?
        (status.placement==="back"?"Lưng":"Hình in"):"Chờ duyệt"}
    </button>
    {open&&<ReviewDialog listing={listing} code={code} manage={manage} changed={changed}
      close={()=>{setOpen(false);trigger.current?.focus({preventScroll:true});}}/>}
  </>;
}
