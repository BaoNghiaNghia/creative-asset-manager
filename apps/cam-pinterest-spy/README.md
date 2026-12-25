# CAM Pinterest Spy Extension & Multi-Lane Node 24 SQLite Companion

Thay thế toàn bộ cụm **5 tiến trình Python + Playwright + Tauri (`scan_pinterest` v65)** trên Máy 2 bằng **1 Chrome Extension Manifest V3** chạy trên **1 Google Chrome Profile thông thường** kết hợp **Local Node 24 SQLite Server (`127.0.0.1:4337`)** không phụ thuộc bất kỳ gói `node_modules` ngoài nào.

## Tính năng chính

1. **Hợp nhất đủ 5 Lane CAM trên 1 trình duyệt Chrome**:
   - **Review UGC (`gatorhats`)**: Tương thích `source-season-v1` và thuật toán xếp hạng bandit 5-cluster (`selfie_wearing_hat`, `hand_holding_hat`, `direct`, `adjacent`, `text_match`) + mở rộng 60 Related Pins.
   - **Stage 0 Keyword & Quote Scout (`gatorhats`)**: Claim dynamic query + manual priority Pin/Keyword, gửi ảnh trích xuất quote qua CAM Gemini OCR (kèm fallback đọc blob ảnh từ trình duyệt khi gặp HTTP `502 quote_scout_image_fetch_failed`), gộp mảnh OCR, tra Google Ads Search Volume và xếp hàng đợi **Deep-Dive bền vững trong SQLite** (150 Related Pins, `style_max_depth=3`, `market_max_depth=4`).
   - **Cap Stack Library (`gatorhats`)**: Chỉ kích hoạt khi CAM bật queue; lọc trùng lặp bằng `OffscreenCanvas` **64-bit dHash + 8×8 RGB** (Hamming ≤ 5, ΔRGB ≤ 75) + Jaccard caption ≥ 0.78, lưu cache fingerprint vào SQLite.
   - **TikTokShop (`tiktokshop`)**: Tách biệt hoàn toàn bằng `RRUGC_TIKTOKSHOP_AGENT_ID` & `RRUGC_TIKTOKSHOP_SCOUT_TOKEN` ngay ở tầng Node Relay.
   - **Typography Design Scout (1-Shot)**: Chạy trực tiếp từ nút trên Side Panel (`Stage 0 Seed-Only` không cần tab hoặc `Seed + Tìm mới trên Pinterest`, upload multipart ≤ 8 MB).
2. **Năng lực Pinterest Spy chủ động**:
   - **Compact Right Dock (`12vw` Shadow DOM)** + **Native Chrome Side Panel**: 1 nút `CHẠY / DỪNG` an toàn ở ranh giới batch, bật/tắt từng lane, chọn phạm vi profile (`All` / `GatorHats` / `TikTokShop`).
   - **1-Click Pin Hover Overlay**: Rê chuột lên bất kỳ thẻ Pin nào để bấm `🔍 Quote+Vol` (trích xuất chữ trên mũ + tra Search Volume + kiểm tra Trademark ngay tại chỗ) hoặc `⭐ Pick` (lưu Pin + đưa vào hàng đợi Deep-Dive).
   - **Pinterest Autocomplete & Guided Search Chips Spy**: Tự động thu thập từ khóa gợi ý khi tìm kiếm trên Pinterest, sàng lọc USPTO Trademark (`trademark.sqlite`) và đồng bộ vào CAM Research Inbox.
   - **Diagnostics & CSV Export (`http://127.0.0.1:4337/`)**: Tra cứu toàn bộ lịch sử Quotes, Search Volume, Pins, Keyword Tree, kiểm tra Trademark và xuất CSV.

## Bảo mật & Tương thích CAM Backend

- Giữ đúng giao thức `client_version = "rrugc-scout-v66-spy-ext-1.0.0"` để tương thích 100% với bộ lọc phiên bản `rrugc-scout-v<N>` trên CAM (`source_plan_only` & fair-share).
- **Không lưu Bearer Token trong Chrome Extension**: `RRUGC_SCOUT_TOKEN` và `RRUGC_TIKTOKSHOP_SCOUT_TOKEN` chỉ nằm ở `data/cam-pinterest-config.json` / `scout.local.env` phía Node Server (`127.0.0.1:4337`), mọi lệnh ghi đều kiểm tra `Origin` và header `X-CAM-Pinterest-Spy: extension`.
- Tiết kiệm băng thông bằng `chrome.declarativeNetRequest` chặn autoplay video/font **chỉ riêng trên 2 tab Auto-Scout**, giữ nguyên 100% Chrome HTTP Image Cache và không ảnh hưởng các tab Pinterest người dùng tự lướt.

## Quy trình Cutover trên Máy 2 (`DESKTOP-KLNUCK8`) hoặc Máy 3 (`DESKTOP-3FR0LF0`)

1. **Dừng sạch Scout cũ**: Mở Tauri `RRUGC Scout Manager` trên Máy 2, bấm **Pause all** để giải phóng lease hiện tại.
2. **Import Pairing & Lịch sử (1 lần duy nhất)**:
   - Chạy `IMPORT_FROM_SCAN_PINTEREST.cmd` (tự động nhận diện `D:\Bot_Tool_Auto_Game\scan_pinterest` hoặc `D:\Desify_Agentic\scan_pinterest`).
   - Toàn bộ cặp Agent Token và hàng chục nghìn Pin/Quote trong `*-history.json` sẽ được nạp vào `data\cam-pinterest-spy.sqlite`.
3. **Khởi động Local Node 24 Server**:
   - Yêu cầu Node.js `>= 24.0.0` (ví dụ `D:\CodeLocalEnv\node-v24.22.0-win-x64\node.exe`).
   - Chạy `START_PINTEREST_SPY.cmd` -> Dashboard mở tại `http://127.0.0.1:4337/`.
4. **Cài Extension vào Google Chrome chính**:
   - Mở `chrome://extensions/`, bật **Developer mode**, chọn **Load unpacked** -> trỏ tới thư mục `D:\CAM Pinterest Spy\extension`.
   - Mở `https://www.pinterest.com/` (đã đăng nhập tài khoản Pinterest), thanh **CAM PIN SPY** sẽ hiện bên phải -> bấm **▶ CHẠY**.

## Chạy kiểm thử tự động

```powershell
node --test tests/pinterest-spy.test.mjs
```
