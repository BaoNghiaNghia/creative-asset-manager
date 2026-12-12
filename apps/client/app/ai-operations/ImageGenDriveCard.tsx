import { useEffect, useRef, useState } from "react";
import "./ImageGenDriveCard.css";

export type DriveStatus = {
  configured: boolean;
  connected: boolean;
  reconnect_required: boolean;
  upload_ready: boolean;
  sharing_status: string;
  account_email?: string | null;
  expected_account_email?: string | null;
  reason?: string | null;
  credential_state?: string;
  error_code?: string | null;
  folder_url?: string;
};

const statusPath = "/api/auth/google/imagegen-drive/status";
const connectPath = "/api/auth/google/connect-imagegen-drive";
const folderPrefix = "https://drive.google.com/drive/folders/";

export function describeDrive(s: DriveStatus) {
  if (!s.configured) return { title: "Chưa cấu hình", help: "Cần khai báo thư mục ImageGen và tài khoản chủ sở hữu trên máy chủ CAM." };
  if (s.credential_state === "status_unavailable") return { title: "Chưa đọc được kết nối", help: "Hãy kiểm tra lại khi dịch vụ lưu trạng thái hoạt động." };
  if (s.error_code === "managed_storage_client_invalid") return { title: "Cấu hình OAuth không hợp lệ", help: "Quản trị viên cần kiểm tra OAuth Client của CAM trong Google Cloud trước khi cấp quyền lại." };
  if (s.reason === "wrong_account") return { title: "Sai tài khoản", help: "Kết nối lại bằng tài khoản Google sở hữu thư mục ImageGen.", connect: true };
  if (s.reconnect_required || s.credential_state === "reconnect_required") {
    const rejected = ["google_refresh_token_rejected", "managed_storage_refresh_rejected"].includes(s.error_code || "");
    return { title: s.credential_state === "not_connected" ? "Chưa kết nối" : "Cần kết nối lại",
      help: (rejected ? "Google đã từ chối gia hạn quyền truy cập. " : "") +
        "Chọn tài khoản chủ thư mục ImageGen và cấp quyền trên Google. CAM sẽ tự kiểm tra khi bạn quay lại.", connect: true };
  }
  if (s.connected && s.upload_ready && ["restricted", "link_viewer"].includes(s.sharing_status)) {
    return { title: "Sẵn sàng tải lên", ready: true, help: s.sharing_status === "link_viewer"
      ? "Có quyền ghi. Liên kết chỉ cho phép xem."
      : "Có quyền ghi. Thư mục giới hạn truy cập." };
  }
  if (s.reason === "sharing_policy" || s.sharing_status === "public") return {
    title: "Kiểm tra chia sẻ", help: "Mở thư mục và bỏ quyền sửa công khai. Chọn chế độ Bị hạn chế hoặc chỉ cho phép xem qua liên kết nếu chính sách CAM cho phép." };
  if (s.reason === "owner_or_write_access") return { title: "Thiếu quyền ghi", help: "Kiểm tra chủ sở hữu và quyền thêm tệp vào thư mục ImageGen, sau đó kiểm tra lại." };
  return { title: "Chưa xác minh được", help: "CAM chưa xác nhận được quyền ghi. Kiểm tra lại sau ít phút." };
}

export function ImageGenDriveCard({ onStatus, sharedAccount = false }: { onStatus?: (value: DriveStatus | null) => void; sharedAccount?: boolean } = {}) {
  const [data, setData] = useState<DriveStatus | null>(null);
  const [busy, setBusy] = useState(true);
  const [failed, setFailed] = useState(false);
  const [round, setRound] = useState(0);
  const card = useRef<HTMLElement>(null);
  const [outcome] = useState(() => typeof window === "undefined" ? null :
    new URLSearchParams(window.location.search).get("managed_storage"));
  useEffect(() => {
    if (window.location.hash === "#imagegen-drive-oauth" || outcome?.startsWith("imagegen_")) {
      card.current?.scrollIntoView?.({ block: "start" });
      if (outcome?.startsWith("imagegen_")) card.current?.focus({ preventScroll: true });
    }
    const restore = (event: PageTransitionEvent) => { if (event.persisted) setRound(n => n + 1); };
    window.addEventListener("pageshow", restore);
    return () => window.removeEventListener("pageshow", restore);
  }, [outcome]);
  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    setBusy(true);
    setFailed(false);
    setData(null);
    onStatus?.(null);
    const timer = window.setTimeout(() => controller.abort(), 30000);
    void (async () => {
      try {
        const response = await fetch(statusPath, { credentials: "same-origin", cache: "no-store", signal: controller.signal });
        if (!response.ok) throw new Error();
        const value = await response.json();
        if (!["configured", "connected", "reconnect_required", "upload_ready"].every(k => typeof value?.[k] === "boolean")
          || typeof value.sharing_status !== "string") throw new Error();
        if (active) { setData(value); onStatus?.(value); }
      } catch {
        if (active) setFailed(true);
      } finally {
        clearTimeout(timer);
        if (active) setBusy(false);
      }
    })();
    return () => { active = false; clearTimeout(timer); controller.abort(); };
  }, [round, onStatus]);

  const status = data && describeDrive(data);
  const folder = data?.folder_url;
  const validFolder = typeof folder === "string" && folder.startsWith(folderPrefix) && /^[a-zA-Z0-9_-]{10,160}$/.test(folder.slice(folderPrefix.length));
  const account = data?.expected_account_email || data?.account_email;
  const callbackError = round === 0 && outcome === "imagegen_error";
  return <section className="cam-drive-card" ref={card} tabIndex={-1} id="imagegen-drive-oauth" aria-labelledby="imagegen-drive-title">
    <header>
      <span className="cam-drive-folder-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M3 7h7l2 2h9v10H3z" /></svg></span>
      <div><h3 id="imagegen-drive-title">ImageGen</h3>
        <p>Lưu ảnh &amp; video tạo từ CAM</p></div>
      <strong role="status" data-tone={busy ? "pending" : status?.ready ? "ok" : "warn"}>
        {busy ? "Đang kiểm tra…" : failed ? "Không tải được trạng thái" : status?.title}
      </strong>
    </header>
    {callbackError && <p role="alert">Kết nối vừa rồi chưa thành công. Kiểm tra tài khoản và quyền Google đã cấp.</p>}
    {failed && <p role="alert">Không thể kiểm tra Drive. Hãy thử lại hoặc đăng nhập CAM bằng tài khoản quản trị nền tảng.</p>}
    <div className="cam-provider-note">
      {status && <p>{status.help}</p>}
      {!sharedAccount && typeof account === "string" && account.includes("*") && <p>{data?.expected_account_email ? "Chủ thư mục" : "Tài khoản đã lưu"} · <b>{account}</b></p>}
    </div>
    <div className="cam-drive-actions">
      {status?.connect && <a className="cam-drive-connect" href={connectPath}>Kết nối lại ImageGen</a>}
      <button type="button" disabled={busy} onClick={() => setRound(n => n + 1)}>Kiểm tra lại</button>
      {validFolder && <a href={folder} rel="noopener noreferrer" target="_blank">Mở thư mục Drive ↗</a>}
    </div>
    <details className="cam-provider-details cam-provider-config"><summary>Trợ giúp OAuth</summary>
      <p>Quản trị viên dự án Google Cloud cần kiểm tra mục <a href="https://console.cloud.google.com/auth/audience" target="_blank" rel="noopener noreferrer">Google Auth Platform → Audience ↗</a>. Nếu ứng dụng External đang ở Testing, chuyển sang Production theo yêu cầu của Google, rồi kết nối lại Drive. Google vẫn có thể thu hồi quyền đã cấp.</p>
    </details>
  </section>;
}
