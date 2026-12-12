import { type FormEvent, type ReactNode, useEffect, useRef, useState } from "react";
import {
  getManagedStorageOAuthStatus,
  saveManagedStorageRefreshToken,
  testManagedStorageRefreshToken,
  type ManagedStorageCredentialCheck,
  type ManagedStorageOAuthStatus,
} from "../../features/ai_operations";

const formattedTime = (value: string | null) =>
  value ? new Date(value).toLocaleString("vi-VN") : "Chưa có";

const credentialSource = (source: ManagedStorageOAuthStatus["source"]) =>
  source === "database" ? "Database đã mã hóa" : "Chưa kết nối";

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

export function ManagedStorageCredentialStatus({ status, onReload, children, sharedAccount = false }: { status: ManagedStorageOAuthStatus; onReload?: () => void; children?: ReactNode; sharedAccount?: boolean }) {
  const ready = status.connected && !status.reconnect_required && status.folder_write_ready === true;
  const connected = status.connected && !status.reconnect_required;
  const folder = status.folder_url;
  const validFolder = typeof folder === "string" && /^https:\/\/drive\.google\.com\/drive\/folders\/[A-Za-z0-9_-]{10,128}$/.test(folder);
  const label = ready ? "Sẵn sàng tải lên" : status.reconnect_required ? "Cần kết nối lại" : status.folder_check === "no_write_access" ? "Thiếu quyền ghi" : connected ? "Chờ xác minh quyền ghi" : "Chưa xác minh";
  return <>
    <header className="ops-managed-storage-header">
      <ManagedStorageHeading />
      <div className="ops-managed-storage-actions">
        <span className={`ops-connection ${ready ? "ok" : "off"}`}>
          {label}
        </span>
      </div>
    </header>
    <div className="cam-provider-note">
    {!connected && status.root_folder_configured && <p className="ops-managed-storage-guidance">
      {!status.reconnect_required ? "Chưa đọc được trạng thái. Hãy kiểm tra lại sau." : <>
        <strong>Cần thao tác:</strong> Chọn tài khoản Google Drive dùng cho CAM. CAM lưu kết nối riêng cho thư mục này.{" "}
        <a href="/api/auth/google/connect-managed-storage">Kết nối lại Managed Storage</a>
      </>}
    </p>}
    {connected && <p>{ready ? "Có quyền ghi vào thư mục." : "Chưa xác minh được quyền ghi vào thư mục."}</p>}
    {connected && !sharedAccount && <p>Tài khoản · <b>{status.account_email || "Chưa xác định"}</b></p>}
    {status.account_matches_imagegen_owner === false && <p className="ops-managed-storage-guidance">Tài khoản khác với tài khoản ImageGen.</p>}
    {!status.root_folder_configured && <p>Chưa cấu hình thư mục.</p>}
    </div>
    <div className="cam-drive-actions">
      {onReload && <button type="button" onClick={onReload}>Kiểm tra lại</button>}
      {validFolder && <a href={folder!} rel="noopener noreferrer" target="_blank">Mở thư mục Drive ↗</a>}
    </div>
    <details className="cam-provider-details cam-provider-config"><summary>Chi tiết</summary><dl className="ops-managed-storage-facts">
      <div><dt>Tài khoản Google</dt><dd>{status.account_email || "Chưa xác định"}</dd></div>
      <div><dt>Nguồn xác thực</dt><dd>{credentialSource(status.source)}</dd></div>
      <div>
        <dt>Thư mục hoạt động</dt>
        <dd>{status.folder_name || (status.root_folder_configured ? "Đã cấu hình" : "Chưa cấu hình")}</dd>
        {status.root_folder_configured && <small>Nhận diện bằng Folder ID</small>}
      </div>
      <div><dt>Cập nhật gần nhất</dt><dd>{formattedTime(status.updated_at)}</dd></div>
    </dl>{children}</details>
  </>;
}

export function ManagedStorageRefreshTokenForm({
  token, visible, busy, result, onTokenChange, onToggleVisible, onSubmit,
}: {
  token: string;
  visible: boolean;
  busy: "test" | "save" | null;
  result: ManagedStorageCredentialCheck | null;
  onTokenChange: (value: string) => void;
  onToggleVisible: () => void;
  onSubmit: (save: boolean) => void;
}) {
  const submit = (event: FormEvent) => {
    event.preventDefault();
    onSubmit(true);
  };
  return <form className="ops-managed-storage-token-form" onSubmit={submit}>
    <div className="ops-managed-storage-token-copy">
      <h4>Refresh token</h4>
      <p>Token is encrypted and saved immediately. Use the separate token check to verify active-folder access before enabling cleanup.</p>
    </div>
    <div className="ops-managed-storage-token-controls">
      <label>
        <span>Google OAuth refresh token</span>
        <div className="ops-managed-storage-token-input">
          <input
            aria-label="Google Managed Storage refresh token"
            type={visible ? "text" : "password"}
            value={token}
            autoComplete="new-password"
            spellCheck={false}
            onChange={(event) => onTokenChange(event.target.value)}
            placeholder="Nhập refresh token"
          />
          <button type="button" className="secondary" onClick={onToggleVisible}>
            {visible ? "Ẩn" : "Hiện"}
          </button>
        </div>
      </label>
    </div>
    <div className="ops-managed-storage-token-actions">
      <button type="button" className="secondary" disabled={!token.trim() || busy !== null} onClick={() => onSubmit(false)}>
        {busy === "test" ? "Đang kiểm tra…" : "Kiểm tra token"}
      </button>
      <button type="submit" disabled={!token.trim() || busy !== null}>
        {busy === "save" ? "Saving..." : "Save token"}
      </button>
    </div>
    {result && <p className="ops-inline-success" role="status">
      {result.saved
        ? "Token encrypted and saved. Folder access has not been checked."
        : "Token is valid. Folder access: " + (result.folder_access === "READ_WRITE" ? "read/write" : result.folder_access)}
      {result.account_email ? " / " + result.account_email : ""}
    </p>}
  </form>;
}

export function ManagedStorageCredentialSettings({ onStatus, sharedAccount = false }: { onStatus?: (value: ManagedStorageOAuthStatus | null) => void; sharedAccount?: boolean } = {}) {
  const [status, setStatus] = useState<ManagedStorageOAuthStatus | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [token, setToken] = useState("");
  const [tokenVisible, setTokenVisible] = useState(false);
  const [busy, setBusy] = useState<"test" | "save" | null>(null);
  const [checkResult, setCheckResult] = useState<ManagedStorageCredentialCheck | null>(null);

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
  useEffect(() => { void load(); return () => { generation.current++; }; }, []);

  const submitToken = async (save: boolean) => {
    if (!token.trim() || busy) return;
    setBusy(save ? "save" : "test");
    setError("");
    setCheckResult(null);
    try {
      const result = save
        ? await saveManagedStorageRefreshToken(token.trim())
        : await testManagedStorageRefreshToken(token.trim());
      setCheckResult(result);
      if (save) {
        setToken("");
        setTokenVisible(false);
        await load();
      }
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Không thể kiểm tra refresh token.");
    } finally {
      setBusy(null);
    }
  };

  return <section className="ops-managed-storage-card" aria-labelledby="managed-storage-title">
    {(!status || loading) && <header className="ops-managed-storage-header"><ManagedStorageHeading /></header>}
    {loading && <p className="ops-managed-storage-loading" aria-busy="true">Đang tải thông tin kết nối…</p>}
    {!loading && error && <p className="ops-inline-error" role="alert">
      {error} <button type="button" onClick={() => void load()}>Thử lại</button>
    </p>}
    {!loading && status && <ManagedStorageCredentialStatus status={status} onReload={() => void load()} sharedAccount={sharedAccount}>
    {status.root_folder_configured && <details className="cam-provider-details cam-provider-manual"><summary>Token thủ công</summary>
      <ManagedStorageRefreshTokenForm
        token={token}
        visible={tokenVisible}
        busy={busy}
        result={checkResult}
        onTokenChange={(value) => { setToken(value); setCheckResult(null); }}
        onToggleVisible={() => setTokenVisible((value) => !value)}
        onSubmit={(save) => void submitToken(save)}
      />
    </details>}
    </ManagedStorageCredentialStatus>}
  </section>;
}
