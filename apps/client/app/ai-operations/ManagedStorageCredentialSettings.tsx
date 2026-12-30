import { useEffect, useRef, useState } from "react";
import {
  getManagedStorageOAuthStatus,
  type ManagedStorageOAuthStatus,
} from "../../features/ai_operations";

function ManagedStorageIcon() {
  return <span className="ops-managed-storage-icon" aria-hidden="true">
    <svg viewBox="0 0 24 24">
      <path d="M3 7h7l2 2h9v10H3z" />
    </svg>
  </span>;
}

function ManagedStorageHeading() {
  return <div className="ops-managed-storage-heading">
    <ManagedStorageIcon />
    <div>
      <h3 id="managed-storage-title">Managed Storage</h3>
      <p>Kho tệp tạm của CAM</p>
    </div>
  </div>;
}

export function ManagedStorageCredentialStatus({ status, onReload, sharedAccount = false }: { status: ManagedStorageOAuthStatus; onReload?: () => void; sharedAccount?: boolean }) {
  const connected = status.connected && !status.reconnect_required;
  const ready = connected && status.folder_write_ready === true;
  const folder = status.folder_url;
  const validFolder = typeof folder === "string" && /^https:\/\/drive\.google\.com\/drive\/folders\/[A-Za-z0-9_-]{10,128}$/.test(folder);
  const unavailable = status.credential_state === "status_unavailable";
  const invalidClient = status.error_code === "managed_storage_client_invalid";
  const canReconnect = status.root_folder_configured && !unavailable && !invalidClient && (connected || status.reconnect_required);
  const label = !status.root_folder_configured ? "Chưa cấu hình" : invalidClient ? "Lỗi OAuth Client" : unavailable ? "Chưa xác minh" : ready ? "Sẵn sàng tải lên" : status.reconnect_required ? "Cần kết nối lại" : status.folder_check === "no_write_access" ? "Thiếu quyền ghi" : "Chờ xác minh quyền ghi";
  return <>
    <header className="ops-managed-storage-header">
      <ManagedStorageHeading />
      <div className="ops-managed-storage-actions"><span className={`ops-connection ${ready ? "ok" : "off"}`} role="status">{label}</span></div>
    </header>
    <div className="cam-provider-note">
      {!sharedAccount && <p>Tài khoản · <b>{status.account_email || "Chưa xác minh"}</b></p>}
      {status.account_matches_imagegen_owner === false && <p className="ops-managed-storage-guidance">Tài khoản khác với ImageGen.</p>}
      {invalidClient && <p>Kiểm tra OAuth Client trong Google Cloud.</p>}
      {!invalidClient && !unavailable && status.reconnect_required && <p>Cấp lại quyền trên Google.</p>}
    </div>
    <div className="cam-drive-actions cam-drive-row-actions">
      {onReload && <button type="button" aria-label="Kiểm tra lại Managed Storage" onClick={onReload}>Kiểm tra</button>}
      {validFolder && <a aria-label="Mở thư mục Managed Storage" href={folder!} rel="noopener noreferrer" target="_blank">Mở thư mục ↗</a>}
      {canReconnect && <a aria-label="Kết nối lại Managed Storage" className={status.reconnect_required ? "cam-drive-reconnect cam-drive-connect" : "cam-drive-reconnect"} href="/api/auth/google/connect-managed-storage">Kết nối lại</a>}
    </div>
  </>;
}

export function ManagedStorageCredentialSettings({ onStatus, sharedAccount = false }: { onStatus?: (value: ManagedStorageOAuthStatus | null) => void; sharedAccount?: boolean } = {}) {
  const [status, setStatus] = useState<ManagedStorageOAuthStatus | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const generation = useRef(0);
  const load = async () => {
    const request = ++generation.current;
    setLoading(true);
    setStatus(null);
    onStatus?.(null);
    setError("");
    try {
      const value = await getManagedStorageOAuthStatus();
      if (request !== generation.current) return;
      setStatus(value);
      onStatus?.(value);
    } catch {
      if (request === generation.current) setError("Không thể tải trạng thái Managed Storage.");
    } finally {
      if (request === generation.current) setLoading(false);
    }
  };
  useEffect(() => {
    void load();
    const restore = (event: PageTransitionEvent) => { if (event.persisted) void load(); };
    window.addEventListener("pageshow", restore);
    return () => { generation.current++; window.removeEventListener("pageshow", restore); };
  }, []);

  return <section className="ops-managed-storage-card" aria-labelledby="managed-storage-title">
    {(!status || loading) && <header className="ops-managed-storage-header"><ManagedStorageHeading /></header>}
    {loading && <p className="ops-managed-storage-loading" aria-busy="true">Đang tải thông tin kết nối…</p>}
    {!loading && error && <p className="ops-inline-error" role="alert">
      {error} <button type="button" onClick={() => void load()}>Thử lại</button>
    </p>}
    {!loading && status && <ManagedStorageCredentialStatus status={status} onReload={() => void load()} sharedAccount={sharedAccount} />}
  </section>;
}
