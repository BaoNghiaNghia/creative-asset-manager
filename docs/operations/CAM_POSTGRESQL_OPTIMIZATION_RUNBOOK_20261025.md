# CAM PostgreSQL — Runbook tối ưu production v1.1

**Ngày cập nhật:** 25/10/2026 (Asia/Ho_Chi_Minh)
**Nhánh nguồn:** `main`
**Database:** `creative_asset_manager` / PostgreSQL 16
**Mục tiêu:** Giảm CPU/IO của claim job, điều chỉnh autovacuum và index, dọn dữ liệu đủ điều kiện, giữ nguyên tính đúng đắn của các pipeline.

## 1. Phạm vi mới và quyết định

Theo yêu cầu ngày 25/10/2026, **loại khỏi kế hoạch thực thi hai giai đoạn cũ: P1 (Backup/restore) và P4 (A/B hiệu năng)**. Không yêu cầu hoàn thành hai giai đoạn đó để tiếp tục P2, P3, P5, P6 hoặc P7.

- **Không** triển khai restore, tạo volume bổ sung hay phép thử so sánh A/B như một phần của runbook tối ưu này.
- **Có** kiểm tra dung lượng, SQL chỉ đọc, test tính đúng đắn, đo số liệu vận hành trước/sau khi kích hoạt và rollback khi có lỗi.
- **Không** sửa hoặc vượt qua các cơ chế backup/retention/authorization vốn có của ứng dụng. Nếu nghiệp vụ xóa bị ứng dụng chặn, giữ nguyên dữ liệu và chuyển sang công việc không phá hủy.
- Chỉ cập nhật kế hoạch trong lượt này; không áp dụng DDL, DML, chỉnh worker, cập nhật production hoặc giải phóng hold.

**Mã bước giữ nguyên** để bảo toàn khả năng đối chiếu các checkpoint và commit cũ: P0 → P2 → P3 → P5 → P6 → P7. Lịch sử runbook v1.0 vẫn có thể truy xuất trong Git.

## 2. Baseline đã xác nhận (P0)

| Nhóm | Quan sát |
|---|---|
| Toàn database | Khoảng 4.04 GB ở lần đo mới; 195 bảng, 704 index ở lần kiểm kê ban đầu |
| `processing_jobs` | Khoảng 1.86 GB, trong đó index khoảng 1.31 GB |
| Dữ liệu cần bảo vệ | 117.026 job `search_index_sync`/`visual_index_sync` đang giữ lịch tới 01/01/2099, đã đối soát đủ ID |
| Nhóm đến hạn nhưng bị policy chặn | 6.057 job `video_analyze`; không được tự bật lại provider |
| Nhóm cần kiểm tra backpressure | 3.352 job `asset_store`; chưa xác nhận toàn bộ có thể claim |
| Autovacuum | Đã bật; default vacuum scale factor 0.20; `processing_jobs` ~66–67 nghìn dead tuples, dưới ngưỡng mặc định ~175 nghìn ở lần đo |
| Truy vấn claim | Có các nhánh JOIN policy và Sort theo priority/fairness; `FOR UPDATE SKIP LOCKED` phải được giữ nguyên |
| Dung lượng ổ production | Khoảng 9.1 GiB trống tại checkpoint trước; cần đo lại trước từng thao tác |

**Giới hạn của số liệu:** `pg_stat_database` và `pg_stat_user_indexes` là bộ đếm tích lũy; `n_live_tup`/`n_dead_tup` là ước lượng. Không kết luận bảng trống hoặc index thừa chỉ dựa trên những thống kê này.

### P0 — Thao tác lặp lại

1. Ghi nhận commit `main`, DB size, filesystem free bytes, phiên đang chờ khóa, dead tuples và hoạt động vacuum.
2. Chạy script read-only `scripts/cam-pg-claim-baseline-readonly.sh` để lấy 3–5 mẫu khi thực sự cần so sánh xu hướng.
3. Đối soát nhóm hold: tổng số, liên kết ID, lịch `2099-01-01`; không sửa `next_attempt_at`.
4. Lưu mẫu theo ngày giờ, không đưa secret, tenant ID, row payload hoặc dữ liệu khách hàng vào log.
5. Cập nhật số liệu và trạng thái công việc vào mục nhật ký cuối tài liệu.

## 3. Cổng an toàn còn áp dụng

| Cổng | Yêu cầu tối thiểu | Khi không đạt |
|---|---|---|
| **S0 — Baseline** | Có mẫu thống kê mới và kiểm tra trạng thái API/worker | Chỉ tiếp tục đọc/đối chiếu |
| **S1 — Dung lượng & tải** | Còn ≥8 GiB trống, đủ headroom riêng cho WAL/index; không có lock wait kéo dài | Không chạy bảo trì nặng |
| **S2 — Tính đúng đắn** | Unit/integration tests và test PostgreSQL 2 session cho fairness, policy, `SKIP LOCKED`, không rerun completed | Không kích hoạt code claim mới |
| **S3 — Canary & rollback** | Thay đổi có thể đảo ngược, quan sát 15–30 phút và `/live` / `/ready` PASS | Tắt cờ hoặc revert bản phát hành; không tự sửa lịch sử pipeline |
| **S4 — Retention** | Chạy dry-run, kiểm tra FK/idempotency/asset-storage links; hệ thống nghiệp vụ cho phép xóa | Không xóa; không bypass guard mặc định |

Các cổng **không yêu cầu một giai đoạn backup/restore riêng hoặc một đợt A/B**. Các ràng buộc bảo toàn dữ liệu trong source vẫn giữ nguyên; xóa dữ liệu quan trọng không được phép nếu chưa có bằng chứng hợp lệ theo chính sách ứng dụng.

## 4. Danh sách giai đoạn còn hiệu lực

| Giai đoạn | Việc cần làm | Trạng thái |
|---|---|---|
| **P0 — Baseline** | Kiểm kê bảng, index, lock, vacuum và đối soát hold | **Đã có baseline; lấy lại mẫu trước khi sửa** |
| **P2 — Autovacuum** | Tối ưu ngưỡng cho bảng có churn lớn; xem xét VACUUM/ANALYZE bình thường | **Sẵn sàng triển khai khảo sát/canary** |
| **P3 — Claim & policy** | Lọc sớm nhóm bị policy chặn, tối ưu claim; giữ fairness/priority/`SKIP LOCKED` | **Đã xác định điểm nóng; cần test chức năng trước kích hoạt** |
| **P5 — Index** | Phân loại index lớn, trùng/không hiệu quả, đánh giá bloat thật | **Chưa thay đổi index** |
| **P6 — Dọn dữ liệu** | Dọn retention được phép, log hết hạn, đối soát incident/Storage/AI | **Chỉ dry-run, xóa phải qua guard ứng dụng** |
| **P7 — Lưu trữ dài hạn** | Thiết kế partition/archival, không phá FK/unique/idempotency | **Thiết kế, chưa migration** |

### P2 — Tối ưu autovacuum

**Mục đích:** Chống tích tụ dead tuples trong `processing_jobs`, giảm chi phí đọc heap/index.

1. Đo `n_live_tup`, `n_dead_tup`, `n_mod_since_analyze`, `last_autovacuum`, `last_autoanalyze`, `relfrozenxid` và hoạt động IO/CPU tại thời điểm xử lý.
2. Tính ngưỡng autovacuum thực tế: `autovacuum_vacuum_threshold + autovacuum_vacuum_scale_factor * reltuples`. Đối chiếu bảng có churn cao, tránh thay đổi ngưỡng toàn cluster.
3. Thử một thay đổi reloptions nhỏ, có thể đảo ngược, trên **một bảng một lần** nếu có bằng chứng rõ ràng. Ví dụ để xem xét: `processing_jobs` vacuum scale factor 0.08 và analyze scale factor 0.03; đây **không phải cấu hình đã áp dụng**.
4. Giám sát autovacuum frequency/duration, IO, CPU, lock, dead tuples trong 15–30 phút và theo chu kỳ dài hơn. Nếu regression, reset reloptions theo change log.
5. Chỉ xem xét `VACUUM (ANALYZE)` thường khi phù hợp tải; **không dùng `VACUUM FULL`** cho production đang phục vụ.

**Đạt:** tần suất vacuum phù hợp hơn, dead tuples không tăng kéo dài và không làm worker/API chậm đi.

### P3 — Tối ưu claim và policy

1. Dùng query thực từ `TenantAwareJobClaimer` và script `scripts/cam_pg_claim_plan_readonly.py` để xem kế hoạch SQL mà không thực hiện claim.
2. Ưu tiên tránh quét vô ích các nhóm bị chặn ở mức tenant/job type/provider. Xem xét backoff khi một nhóm không đủ policy/quota, nhưng phải cập nhật khi policy/quota thay đổi.
3. **Không release** 117.026 job hold; **không** tự bật provider Video bị disabled; không tự thay đổi quyết định Managed Storage backpressure.
4. Giữ thứ tự ưu tiên, fairness, policy checks, limit theo tenant/provider, quota được kiểm tra tại lúc claim, và `FOR UPDATE SKIP LOCKED`.
5. Dùng test unit/integration, test đồng thời hai session trên môi trường thích hợp, xác minh không claim trùng và không thay đổi kết quả nghiệp vụ. Không cần một giai đoạn so sánh hiệu năng A/B riêng.
6. Triển khai nhỏ/có feature flag khi các cổng S0–S3 đạt; theo dõi thời gian query, CPU, buffer, lock, pending/due counts. Rollback ngay nếu thiếu công bằng hoặc rerun job hoàn tất.

**Đạt:** giảm scan/poll vô ích mà vẫn bảo toàn kết quả claim hợp lệ.

### P5 — Rà soát index

1. Tổng hợp `pg_relation_size`, `pg_indexes_size`, `idx_scan`, `idx_tup_read`, danh sách index và định nghĩa index theo từng bảng.
2. Rà soát 4 index lớn trên `processing_jobs`; kiểm tra constraint/FK/unique, workload và thời điểm reset stats trước khi cân nhắc index trùng.
3. Không xóa index chỉ vì `idx_scan=0`. Đo bloat bằng phương pháp thích hợp trước khi cân nhắc rebuild.
4. Chỉ lên lịch `REINDEX CONCURRENTLY`/`CREATE INDEX CONCURRENTLY` sau khi xác minh đủ dung lượng cho index mới và WAL, tải thấp, có điểm rollback và cổng S1–S3 đạt.
5. Không sử dụng `REINDEX` chặn bảng hoặc đổi nhiều index đồng thời.

**Đạt:** giảm lượng index/bloat được chứng minh là không hiệu quả, không làm chậm truy vấn quan trọng.

### P6 — Dọn dữ liệu và retention

1. Chạy dry-run bằng nghiệp vụ retention sẵn có, phân loại `application_logs` theo `expires_at` thực tế; không xóa khi không có bản ghi hợp lệ để xóa.
2. Bảo vệ `cam_incident_20261024_job_hold`, `cam_incident_20261024_source_reuse` và các khóa liên kết đến pipeline/asset-storage.
3. Với completed jobs, giữ identity/idempotency; chỉ xem xét tối ưu payload theo nghiệp vụ retention hiện có và khả năng khôi phục do ứng dụng yêu cầu.
4. Kiểm tra FK, Inventory, AI outputs, `asset_storage_objects` và reuse trước khi xóa bất kỳ dữ liệu vật lý nào.
5. Nếu cơ chế retention nội bộ yêu cầu bằng chứng phục hồi mà chưa có, **không bypass**; ghi BLOCKED cho hành động xóa đó rồi tiếp tục P2/P3/P5 không phá hủy.

**Đạt:** chỉ xóa bản ghi quá hạn/đủ điều kiện có bằng chứng, không chạy lại AI, không upload lại, không mất pipeline.

### P7 — Thiết kế lưu trữ dài hạn

- Đánh giá partition/archive cho `processing_jobs` theo thời gian/trạng thái với lưu ý tenant key, unique keys và FK.
- Kiểm tra tác động tới claim fairness, idempotency, completion counts và API truy vấn history.
- Thiết kế data retention policy riêng cho AI analyses, logs và incident evidence.
- Không thực hiện migration/archival hàng loạt chỉ vì dự báo dung lượng.

## 5. Lệnh kiểm tra an toàn (read-only)

Chạy từ nhánh `main` của CAM theo quyền vận hành được cấp:

```bash
# Đo claim liên tiếp 5 mẫu, cách nhau 3 giây
bash scripts/cam-pg-claim-baseline-readonly.sh 5 3

# Xem planner SQLAlchemy, không thực thi claim
PYTHONPATH=apps/api apps/api/.venv/bin/python scripts/cam_pg_claim_plan_readonly.py --role image
PYTHONPATH=apps/api apps/api/.venv/bin/python scripts/cam_pg_claim_plan_readonly.py --role visual
```

SQL thống kê, chạy qua `psql` với quyền SELECT/`pg_stat_*`:

```sql
SET default_transaction_read_only=on;
SET statement_timeout='10s';
SET lock_timeout='2s';
SELECT relname,n_live_tup,n_dead_tup,n_mod_since_analyze,
       last_autovacuum,last_autoanalyze
FROM pg_stat_user_tables
WHERE relname IN ('processing_jobs','asset_ai_analyses','source_assets','asset_pipelines');
SELECT state,wait_event_type,wait_event,count(*)
FROM pg_stat_activity
WHERE datname=current_database()
GROUP BY 1,2,3 ORDER BY count(*) DESC;
SELECT indexrelname,idx_scan,idx_tup_read,
       pg_size_pretty(pg_relation_size(indexrelid))
FROM pg_stat_user_indexes
WHERE relname='processing_jobs'
ORDER BY pg_relation_size(indexrelid) DESC;
```

## 6. Quy trình kích hoạt và rollback

1. Ghi lại nguồn code, SQL/config sẽ đổi, tình trạng các dịch vụ và dữ liệu thống kê.
2. Chỉ thay **một** mục đã được kiểm chứng ở mỗi lần phát hành; không trộn dọn dữ liệu với thay claim.
3. Chạy các test bảo vệ hành vi, kiểm tra kết nối/khóa và khả năng rollback/disable feature.
4. Bật canary hoặc thực hiện bảo trì ngoài giờ cao điểm (khi phù hợp).
5. Theo dõi ít nhất 15–30 phút: CPU/IO, slow query, queue depth, stuck job, lock waits, `/live` và `/ready`.
6. Nếu lỗi: hoàn nguyên config/code đã đổi; ghi số liệu trước/sau, không khôi phục bừa trạng thái pipeline.

**Hard-stop:** không bao giờ tự rerun completed jobs, mở hold 2099, ghi stock, tự approve manager, bypass retention/backup guard trong code, xóa incident evidence, hoặc vượt quyền truy cập của môi trường.

## 7. Nhật ký và bước tiếp theo

- **25/10/2026, trước v1.1:** P0 đã kiểm kê 195 bảng/704 index; P3 đã có quan sát SQLAlchemy EXPLAIN read-only; 47/47 test policy/claim và 2 test planner PASS tại lần kiểm tra trước.
- **25/10/2026, v1.1:** Loại hai giai đoạn cũ theo yêu cầu, điều chỉnh điều kiện của P2/P3/P5/P6 và cổng an toàn. Các công cụ chẩn đoán hiện có không bị xóa khỏi repository. Không thay đổi DB, API, worker hoặc production.
- **Việc xử lý kế tiếp:** P2 — làm mới thống kê autovacuum và xác định reloptions riêng cho `processing_jobs`, sau đó P3 — tối ưu lọc policy theo bằng chứng và test tính đúng đắn. P5/P6/P7 xử lý sau theo cổng tương ứng.

**Trạng thái:** Cập nhật từng checkpoint theo bằng chứng production bên dưới.

### Checkpoint 2026-12-04 — exhausted retry lookup, production only

- Current backend: `7bfc3fa5775a53dff4641ea7879594ae014c91ec`.
- PostgreSQL 16, approximately 984k processing_jobs rows. No new database,
  test environment, claim-policy code change, provider enablement or job
  state change.
- Baseline read-only SELECT equivalent to repository
  `_repair_exhausted_queued_jobs`: custom plan 64.026 ms, 6,596 blocks read,
  zero rows; forced generic plan 509.710 ms, 70,380 shared buffers, zero rows.
- Operational index applied directly to the persistent production database
  (Alembic revision unchanged). The partial predicate intentionally uses
  only the column comparison and fixed cancellation condition so parameterized
  status/due filters can use it even with a generic prepared plan.
- First concurrent creation timed out and left an invalid index; removed only
  that new index concurrently and verified absence. Second attempt during
  lower CPU load succeeded with bounded lock/statement timeouts.
- Definition:

```sql
CREATE INDEX CONCURRENTLY ix_processing_jobs_exhausted_repair
ON public.processing_jobs (status, next_attempt_at)
WHERE cancellation_requested IS FALSE AND attempt_count >= max_attempts;
```

- Both indisvalid and indisready true; size 224 kB. Do not rerun creation
  if an index of that name already exists: inspect its actual definition and
  validity first. For maintenance, separate SET statements from concurrent
  DDL transactions; use lock_timeout 10s, statement_timeout 45s,
  maintenance_work_mem 32MB, max_parallel_maintenance_workers 0. Do not
  rebuild/drop other indexes under this checkpoint.
- Post-change same SELECT predicates: custom 0.078 ms, 7 shared buffer hits;
  forced generic 0.049 ms, 4 hits; both returned zero rows. These are sampled
  execution times, not end-to-end worker speedup. At 10:16:29 ICT the index
  scan counter was 28 (includes verification queries), size 224 kB.
- Rollback if required: `DROP INDEX CONCURRENTLY public.ix_processing_jobs_exhausted_repair;`
  after verifying its identity and bounded lock conditions. No job mutation.
- ANALYZE asset_pipelines completed at 10:17:10 ICT. Read-only synthetic
  settings claim-plan estimates did not materially improve. Main policy claim
  still needs exact-plan analysis; do not weaken storage, fairness, tenant
  policy, retry or lease guards.
- All seven worker health endpoints ready, six notification listeners,
  API/PostgreSQL/Nginx active, OpenVINO ready, zero lock waits at 10:16:16 ICT.
  Long-duration S3 observation remains pending. No Rust activation.
- Keep this operational index in future PostgreSQL maintenance/rebuild
  inventory; reconcile declarative schema through a reviewed future release
  if needed. No additional backend deploy is required for this live index.

### Checkpoint 2026-12-04 10:19–10:22 ICT — due-by-type lookup

- Backend remains `7bfc3fa5775a53dff4641ea7879594ae014c91ec`.
  Live PostgreSQL only; no new database, environment, worker restart,
  job mutation, change to provider policy or Rust activation.
- Production-runtime read-only candidate probes: SQL generated by the current
  SQLAlchemy claimer using live storage gate settings, with only trailing
  FOR UPDATE OF processing_jobs SKIP LOCKED removed for the read-only
  EXPLAIN ANALYZE. Four-second statement timeout. These are sampled unlocked
  SELECT execution times, not production claim latency or controlled P95.
- Baseline visual: 1958.446 ms, 40045 read + 16 hit blocks, zero candidates.
  Image: 2140.378 ms, 35550 read + 613 hit blocks, zero candidates. The
  policy index was scanning ~782k entries for image role and ~38968 blocks
  for visual role; the image storage reservation subplan also scanned
  ~134k pipelines.
- Added one operational index online (Alembic revision unchanged):
```sql
CREATE INDEX CONCURRENTLY ix_processing_jobs_due_type
ON public.processing_jobs (job_type, status, next_attempt_at)
WHERE status IN ('pending','retry') AND cancellation_requested IS FALSE
  AND attempt_count < max_attempts;
```
- Preflight 11 GB disk free, ~3.8 GiB available RAM, no lock waits,
  no long transactions or concurrent maintenance; sampled CPU idle
  recovered before the build. Session limits: lock_timeout 10s,
  statement_timeout 45s, maintenance_work_mem 32MB, no parallel index build.
- Build succeeded, indisvalid/indisready true, 1288 kB. No existing index
  removed. Post-create visual probe used due_type: 154.289 ms, 0 read +
  1093 hit blocks, zero candidates. Image probe 3298.591 ms, 17540 read +
  228 hit blocks, one candidate; fewer blocks but different result/cache/
  concurrent load, so no demonstrated image latency improvement.
- Index scan counter 2866 at 10:22:13 ICT, including diagnostic queries;
  exhausted_repair counter 276. This supports actual use but not a
  controlled whole-system throughput gain. Generic prepared-plan usage
  of the new status-qualified index has not been established.
- Live managed staging is above its configured critical watermark.
  Do not increase capacity, disable backpressure, release reservations
  or delete assets to make benchmarks faster. Read-only alternative
  CASE + scalar correlated reservation lookup: existing 2034.054 ms,
  alternative 2089.903 ms, both zero candidates; not adopted.
- Full ANALYZE assets and processing_jobs succeeded at 10:22:30–31 ICT.
  Estimated live rows 78380 and 984098 respectively; both modification
  counters reset to zero. Previously assets n_live_tup was 2496, while
  reltuples was 74485. Post-ANALYZE repeated execution-plan probe was
  blocked by tool safety checks; no claimed additional speedup.
- Rollback only this index if regression is demonstrated, after verifying
  name, definition, identity and concurrent DDL headroom:
  `DROP INDEX CONCURRENTLY public.ix_processing_jobs_due_type;`
- Keep both operational indexes in maintenance inventory. Do not blindly
  add duplicates or force planner settings; future declarative schema
  reconciliation requires reviewed migration. Longer observation,
  storage gate analysis and generic-plan optimization remain pending.

### Checkpoint 2026-12-04 10:24–10:26 ICT — scoped autovacuum and maintenance

- Production backend remains `7bfc3fa5775a53dff4641ea7879594ae014c91ec`.
  Database creative_asset_manager only. No new database/test environment,
  application deployment, worker restart, job/policy mutation or Rust activation.
- processing_jobs: ~984098 live rows, 62555 dead tuples (6.36%),
  last autovacuum Dec 1, no table reloptions. Global vacuum scale 0.2,
  analyze scale 0.1, both thresholds 50. Applied one reversible table-local
  change with lock_timeout 1s and statement_timeout 5s:
```sql
ALTER TABLE public.processing_jobs SET (
  autovacuum_vacuum_scale_factor=0.08,
  autovacuum_analyze_scale_factor=0.03
);
```
- Verified reloptions. Estimated vacuum threshold 78778 vs ~196870;
  analyze threshold 29573 vs ~98460. This is preventive tuning, not
  measured CPU/latency improvement. Current dead count still below new
  threshold; no large processing_jobs vacuum forced.
- Rollback if maintenance frequency or performance regresses:
  `ALTER TABLE public.processing_jobs RESET (autovacuum_vacuum_scale_factor, autovacuum_analyze_scale_factor);`
  using bounded lock/statement timeouts. Original table reloptions empty.
- Ordinary VACUUM ANALYZE assets, separately, with TRUNCATE FALSE,
  PARALLEL 0, maintenance_work_mem 32MB, vacuum_cost_delay 4ms,
  vacuum_cost_limit 150, lock_timeout 1s, statement_timeout 45s.
  Completed at 10:25:49. Estimated dead tuples 9145 to 0,
  live rows 78380 unchanged; verbose reports 1355 tuples and 7790
  dead item identifiers cleaned, 3067 pages remain, ~38.5MB WAL.
  No live row deletion or filesystem space reclamation claimed.
- Ordinary VACUUM ANALYZE tenant_provider_policies with TRUNCATE FALSE,
  PARALLEL 0, 16MB maintenance memory, 4ms cost delay, bounded timeouts.
  Completed 10:26:15; 18 dead tuples to zero, two live rows preserved.
- Storage observation only: 2586 pending + 6 retry asset_store jobs due;
  2913 stored staging objects associated with 9224 MB of asset data,
  3044 failed staging objects associated with 33 GB (not confirmed
  remote physical usage). Existing critical staging admission gate
  must remain unchanged. Cleanup scheduler already runs critical
  checks every 60s; skipped records rotate updated_at. The storage
  table has very high cumulative updates (~12.46M), a candidate for
  later profiling, not authorization to suppress cleanup or remove data.
  58910 search and 58116 visual pending jobs have no due rows;
  leave hold schedules unchanged.
- 10:26:46 final snapshot: both operational indexes valid/ready
  (11218 due_type scans, 510 exhausted_repair scans); 7/7 local
  workers ready, six LISTEN connections, no lock waits, API/PG/Nginx
  active, ES healthy, OpenVINO ready. Deadlock and temp counters
  unchanged from previous checkpoint. Available RAM 3.8GiB, swap
  1.8/2GiB, disk 11GB free. Swap pressure and long-duration S3
  observation remain open; no claim of total optimization completion.

### Checkpoint 2026-12-04 10:29–10:32 ICT — storage reservation covering index

- Current production backend unchanged at 7bfc3fa5775a53dff4641ea7879594ae014c91ec.
  No new database/environment, job mutation, service restart or deployment.
- Read-only reservation join probe used the sole folder represented by
  stored/uploading/retry staging records, via max(remote_folder_id) in
  a scalar subquery; no folder identifier returned. 2913 storage rows,
  5816 matching pipeline rows. Default plan hash join scanned 134128
  pipelines and took 93.723 ms, 11366 read + 1023 hit blocks. Session-only
  nested-loop diagnostic took 64.221 ms, 1888 read + 13625 hit blocks.
  No global planner configuration changes. Separate staging sum probe
  took 35.135 ms by hash join vs 36.777 ms nested loop; not changed.
- Created operational index directly on production with concurrent DDL
  under lock_timeout 10s, statement_timeout 45s, maintenance_work_mem 32MB,
  max_parallel_maintenance_workers 0. No existing index removed:
```sql
CREATE INDEX CONCURRENTLY ix_asset_pipelines_storage_lookup_cover
ON public.asset_pipelines (tenant_id, asset_id) INCLUDE (id);
```
- Valid/ready, 16 MB. Planner automatically selected nested loop with
  index-only scan; same 5816 rows. Sample timings 39.350 ms
  (2340 read + 9727 hit blocks) and 22.352 ms warm (12067 hits);
  2317 heap fetches. These are reservation subquery probes, not full
  claim timing, controlled P95, or overall CPU savings. Cache/load differ.
- Ordinary VACUUM ANALYZE asset_pipelines completed at 10:30:54 ICT;
  TRUNCATE FALSE, PARALLEL 0, 32MB maintenance memory, 4ms vacuum
  cost delay, cost limit 150, lock_timeout 1s, statement_timeout 60s.
  Dead item identifiers cleaned 3705, estimated dead tuples 3705 to zero,
  all-visible pages 7855 to 11431/11431, estimated live rows 134128
  unchanged. ~39.1MB WAL, no live row deletion or filesystem reclamation.
  Post-vacuum probes 39.286 ms (1830 read + 7920 hit blocks) and
  25.200 ms warm (9750 hits), both zero heap fetches and 5816 rows.
- Rollback if write overhead or other regression warrants: after verifying
  index identity and maintenance headroom, DROP INDEX CONCURRENTLY
  public.ix_asset_pipelines_storage_lookup_cover. Keep all existing
  indexes until a separate evidence-based review; covering index has
  overlapping key columns with ix_asset_pipelines_asset.
- ColorMatch cache-only prototype measured using current production Python,
  Pillow 12.3.0, deterministic in-memory 512px artwork, no DB or new
  dependencies, low-priority serial child processes, two runs per variant.
  Four per-process bounded 8192-entry LRU wrappers for pure color
  transforms; no production code edits. All result digests matched.
  CPU median ms baseline/cache: text 362.85/315.58, mixed
  1762.55/1401.70, complex 3278.81/2983.54. Process peak RSS MiB:
  text 56.34/55.59, mixed 90.81/85.62, complex 94.26/93.20.
  Wall median ms: 1039.36/419.65, 1804.98/1422.04,
  3429.79/3120.55 respectively; variable load and tiny sample, not P95.
  Cache-only gain not consistent across fixtures; do not activate.
  Rust pilot not benchmarked on this release and remains off.
- Final 10:32:18: three valid/ready operational indexes, scan counters
  cover 90947, due_type 20074, exhausted 742 (include diagnostic scans;
  nested-loop probes can produce many index scans per statement).
  Seven workers ready, six listeners, zero lock waits, API/PG/Nginx
  active, ES healthy, OpenVINO ready. Deadlock/temp counters unchanged.
  Disk 11GB free, available RAM 4.0GiB, swap nearly exhausted
  (13MiB free). Stop further heavy profiling/DDL at this checkpoint;
  no swapoff, no service restarts. Observe paging, memory pressure and
  full claim latency before further optimization. Keep staging backpressure,
  retry/hold and provider policy unchanged. Long-duration evaluation open.

### Checkpoint 2026-12-04 10:34–10:36 ICT — memory observation and entity lookup

- Production backend unchanged, 7bfc3fa5775a53dff4641ea7879594ae014c91ec.
  No new database/environment, deploy, restart, business data mutation,
  or Rust activation.
- 10:34 snapshot: available RAM 3.9GiB, swap 2GiB almost full,
  swappiness 60. Visual Encoder MemorySwapCurrent 965734400 bytes
  (~921MiB). PostgreSQL cgroup MemoryCurrent 3059101696 bytes
  includes charged cache; individual process RSS overlaps shared
  pages. Do not sum RSS or infer anonymous memory solely from that
  cgroup figure. vmstat interval samples mostly zero swap in/out;
  no evidence of sustained swap thrashing in these short samples.
  Direct pressure file access blocked by workspace policy. Leave
  swap and global memory settings unchanged; no swapoff.
- Managed cleanup _has_active_jobs uses tenant_id + entity_id IN
  (asset, analysis, incomplete pipeline identities) and active status,
  without entity_type. Existing ix_processing_jobs_entity key order
  (tenant_id, entity_type, entity_id) makes lookup expensive. First
  read-only single-asset probe sampled oldest updated staging stored
  row: 98.861 ms, 965 hit + 8786 read blocks, zero active jobs.
  Stable sample chosen by smallest storage id: 51.361 ms, 8793 hit
  + 8 read blocks, one active job and two rows removed by status.
  These are single-identity SELECT probes, not full cleanup latency.
- Created a full nonpartial lookup index (no status predicate so
  parameterized status filters are not excluded by a partial-index
  predicate). Prior to build: 11GB disk free, 3.9GiB available RAM,
  no lock waits, long transactions, concurrent vacuum/index builds.
  Swap almost full but no sustained paging in short sample. Bounded
  concurrent DDL: lock_timeout 8s, statement_timeout 60s,
  maintenance_work_mem 16MB, max_parallel_maintenance_workers 0.
```sql
CREATE INDEX CONCURRENTLY ix_processing_jobs_tenant_entity_lookup
ON public.processing_jobs (tenant_id, entity_id);
```
- Build succeeded, valid/ready, 42 MB. No index removed. Repeated
  smallest-id sample: 0.259 ms (14 hit + 6 read blocks) and
  0.068 ms warm (20 hits), one active job, two rows removed
  by status, planner uses new index. Generic prepared plan not
  separately measured. Sample results vary with cache/load; do not
  claim whole-system speedup. Keep entity-type index for existing
  users. Monitor update/write overhead of extra full index.
- Rollback if necessary after identity and maintenance preflight:
  DROP INDEX CONCURRENTLY public.ix_processing_jobs_tenant_entity_lookup.
  Maintain operational index inventory; later schema reconciliation
  is separate from this live change.
- Final 10:36:05: four indexes valid/ready, scan counters exhausted
  924, due_type 26842, pipeline cover 270112, entity lookup 978
  (includes diagnostic queries). Seven workers ready, six LISTEN
  connections, zero lock waits, API/PG/Nginx active, ES healthy,
  OpenVINO ready. Deadlocks unchanged at 386; temp files +2 and
  cumulative temp bytes +86269952 (~82.3MiB) across checkpoint,
  consistent with possible index-build sorting but not attributed
  without statement-level evidence. Available RAM 3.9GiB,
  disk ~10GB free, swap free 2.8MiB. Interval vmstat CPU idle
  56–99%, swap out 0, swap in 0–8 KiB/s. No sustained observation,
  no global memory change, no claim of full roadmap completion.
  Stop additional heavy work until fresh resource check. Preserve
  staging backpressure, job protection, retry/hold and tenant policy.

### Checkpoint 2026-12-04 10:38–10:40 ICT — measured cleanup throughput and staging maintenance

- Production backend unchanged at 7bfc3fa5775a53dff4641ea7879594ae014c91ec.
  No new database/environment, service restart, deploy or business row
  mutation. Existing cleanup continues with unchanged protection rules.
- Observed asset_storage_objects 5957 live rows, 12467397 cumulative
  updates, 12401661 HOT updates (~99.47%). Cleanup rotates updated_at
  on ineligible rows. Do not index this mutable ordering column simply
  to improve the small candidate sort; doing so can prevent HOT updates.
  Existing candidate SELECT (limit 300) sampled 9.209 ms before and
  14.965 ms after maintenance, 964 shared hits in both. No speedup
  claimed for this query.
- With bounded lock and statement timeouts, applied:
```sql
ALTER TABLE public.asset_storage_objects SET (autovacuum_vacuum_scale_factor=0.10);
```
  Prior reloptions empty; default scale 0.20. Estimated threshold
  ~1241 to 646. Ordinary VACUUM ANALYZE with TRUNCATE FALSE, PARALLEL 0,
  16MB maintenance_work_mem, 4ms cost delay, cost limit 150,
  statement_timeout 20s, lock_timeout 1s. Succeeded at 10:38:50.
  Vacuum main table elapsed 0.47s; 466 obsolete tuple versions removed,
  308 dead item identifiers cleaned; estimated dead tuples 773 to 0;
  all-visible pages 127 to 479/479; estimated live rows unchanged
  5957; WAL ~1.2MB. Rollback tuning with bounded timeouts:
  ALTER TABLE public.asset_storage_objects RESET (autovacuum_vacuum_scale_factor).
  No filesystem space reclamation claimed. Asset AI analyses has
  9462 estimated dead tuples of 67150 live, 575MB total; no heavy vacuum
  forced here. Preserve existing index definitions.
- Actual completed cleanup jobs: same job type, batch limit 500,
  reason critical_capacity, attempt_count=1. From processing_duration_ms,
  before entity lookup creation: 80880, 96396, 88097 ms (completed
  10:28:47, 10:31:30, 10:33:59); median 88097 ms. Transition job
  completed 10:35:43 took 37121 ms, excluded. After index:
  7761, 8274, 7764 ms (completed 10:36:53, 10:38:03, 10:39:20);
  median 7764 ms. Claimed_at cleared on completion, so group by
  completed_at and estimated processing start using recorded duration.
  All six jobs had one attempt. Observed 91.19% lower median (~11.35x)
  on three samples each, not controlled P95, not a whole-system
  speedup, not proof that equal numbers of assets were removed.
  No cleanup policy or capacity gate changes.
- At 10:39:53: all four indexes valid/ready, scan counts exhausted
  1118, due_type 34564, storage_cover 476328, entity_lookup 5475.
  All seven workers ready, six LISTEN connections, zero lock waits,
  API/PG/Nginx active, ES healthy, OpenVINO ready. Deadlocks 386,
  temp_files 56574, temp_bytes 345913788700 unchanged since prior
  checkpoint. Storage dead tuples 274 after continuing normal writes.
  RAM available 4.0GiB, swap free 133MiB, disk 10GB free, load
  average 1.14/1.72/2.24 on 3 vCPU. Short vmstat interval
  swap in 0–32 KiB/s, swap out 0; earlier transient swap-in burst
  ~9940 KiB/s. Do not infer long-term memory stability. No swapoff
  or global kernel tuning. No additional Rust or new index activated.
  Cleanup runtime target of <15s achieved on these samples; longer
  observation, staging capacity recovery, full claim P95, remaining
  Rust/media evaluation still open.

### Checkpoint 2026-12-04 10:50–10:56 ICT — bounded AI table maintenance

- Live backend remains 7bfc3fa5775a53dff4641ea7879594ae014c91ec; no new DB, environment, restart or business data writes. At 10:50 applied per-table settings to `public.asset_ai_analyses`: vacuum scale factor 0.10, cost delay 5 ms, cost limit 100, with lock timeout 1 s and statement timeout 5 s. Prior reloptions empty. Autovacuum completed at 10:51:30; estimated dead tuples 9462 to 0. Storage autovacuum completed at 10:53:20. At 10:55, 16 completed single-attempt cleanup jobs (limit 500, critical_capacity) since 10:36:05: median 7944.5 ms, P95 8715.8 ms, max 8763 ms. Observational, not whole-queue claim P95.
- `ai_budget_reservations` statistics were stale: reltuples 76875 versus n_live_tup 2032; no recorded vacuum/analyze since stats reset. Bounded ANALYZE completed 10:55:31, refreshed estimates to 82634 live and 13175 dead, total size 69 MB. At 10:55:50 committed table-only settings (lock timeout 1 s, statement timeout 5 s):
```sql
ALTER TABLE public.ai_budget_reservations SET (
  autovacuum_vacuum_scale_factor=0.10,
  autovacuum_analyze_scale_factor=0.05,
  autovacuum_vacuum_cost_delay=5,
  autovacuum_vacuum_cost_limit=100
);
```
  Prior reloptions empty; estimated vacuum threshold 8313 and analyze threshold 4182. Autovacuum completed at 10:56:28; estimated dead tuples 13175 to 0. At 10:56:36 all seven workers ready, encoder OpenVINO ready, API/PG/Nginx active, six listeners, zero lock waits, counters unchanged; 3.9 GiB RAM available, 31 MiB swap free. No forced vacuum, index drop or business data change. Rollback if necessary with bounded lock/statement timeouts:
```sql
ALTER TABLE public.ai_budget_reservations RESET (
  autovacuum_vacuum_scale_factor, autovacuum_analyze_scale_factor,
  autovacuum_vacuum_cost_delay, autovacuum_vacuum_cost_limit
);
ALTER TABLE public.asset_ai_analyses RESET (
  autovacuum_vacuum_scale_factor, autovacuum_vacuum_cost_delay,
  autovacuum_vacuum_cost_limit
);
```
- Observed ~3.9 GiB RAM available, 10 GB disk free, swap nearly full (30 MiB free). Visual encoder accounted for 1131069440 bytes (~1.05 GiB) swapped, 54992896 bytes current memory; CodeLocal service ~1.74 GiB current, ~34 MiB swap; PostgreSQL cgroup current ~2.86 GiB including cache, ~25 MiB swap. Three one-second samples had no swap-in/out, but this does not establish long-term stability. No global swappiness changes, swapoff, encoder restart or memory limits; cold swapped pages do not alone prove a memory leak. Zero lock waits, six queue listeners, counters unchanged at pre-change checks. Remaining: verify budget autovacuum and ongoing health, measure claim P95, evaluate staging capacity and native Rust/media work; avoid concurrent heavy maintenance under memory pressure.

### Checkpoint 2026-12-04 11:01–11:03 ICT — source asset autovacuum and queue audit

- Live `source_assets`: estimated 156404 live and 30952 dead tuples, 278 MB total, ~5.34% cumulative HOT update ratio. Prior reloptions empty. At 11:01:38 applied table-only vacuum scale factor 0.12, cost delay 5 ms, cost limit 100 with lock timeout 1 s and statement timeout 5 s; estimated vacuum threshold 31331 to 18818. Rollback with bounded timeouts:
```sql
ALTER TABLE public.source_assets RESET (
  autovacuum_vacuum_scale_factor, autovacuum_vacuum_cost_delay,
  autovacuum_vacuum_cost_limit
);
```
- Verified exact hold counts: 58910 search_index_sync + 58116 visual_index_sync, all next_attempt_at 2099-01-01, matching P0 baseline. Do not release. Due (pending/retry) video_analyze 6170, asset_store 2592. Preserve existing provider and staging admission rules. Staging stored 2913 records associated with 9224 MB asset data; failed 3044 records associated with 33 GB asset data, not remote physical usage. No row writes or hold changes.
- Five read-only claim activity samples at 2 s intervals 11:02:34–42: observed concurrent claims 0–2, longest observed in-progress query age 1.63 s, not a completed-claim latency or P95. No lock waits in these samples, cumulative deadlocks 386/temp_files 56574/temp_bytes 345913788700 unchanged. Separate earlier sample had one transient transaction-id lock wait. At 11:02:56, 23 completed single-attempt storage cleanup jobs (limit 500, critical_capacity) since 10:36:05: median 7952 ms, P95 8756.7 ms, max 9805 ms. Source autovacuum in heap vacuuming phase (13789/23421 heap blocks vacuumed), completed at 11:03:00. At 11:03:25 estimated dead tuples 30952 to 0, estimated live tuples 137740 (vacuum statistics refresh, not evidence of business row deletion); no active vacuum, no lock waits, six listeners. Other AI tables still zero estimated dead tuples. RAM available 3.9 GiB; swap free only 132 KiB.
- API/PG/Nginx active; 7 workers ready at 11:01:45 and encoder OpenVINO ready at 11:02:56; six queue listeners. RAM available ~3.9 GiB, swap nearly exhausted (44 KiB free), disk free 10 GB earlier. No forced restart, swapoff, global memory tuning, additional Rust activation or test environment/database. Continue bounded read-only checks; avoid parallel heavy maintenance until memory pressure is assessed.

### Checkpoint 2026-12-04 11:05–11:07 ICT — multi-column planner statistics

- `processing_jobs` had no extended statistics. Due date, status and job type are correlated: 117026 held indexing jobs have the same 2099 date. At 11:06:25 applied a reversible catalog-only change with lock timeout 1 s and statement timeout 5 s; then bounded column ANALYZE (15 s timeout) completed successfully:
```sql
CREATE STATISTICS public.st_processing_jobs_type_status_due (mcv)
  ON job_type,status,next_attempt_at FROM public.processing_jobs;
ANALYZE public.processing_jobs (job_type,status,next_attempt_at);
```
  Verified 13 MCV entries; rollback with bounded timeouts: `DROP STATISTICS public.st_processing_jobs_type_status_due;`. ANALYZE refreshes estimates only; no job rows changed. No new index, database, environment, release or restart.
- Existing read-only claim plan script with synthetic settings, EXPLAIN without ANALYZE: estimated total costs image 1308172.34 to 1288909.32, video-heavy 1269.13 to 1221.52, visual 301908.31 to 297488.13. SKIP LOCKED preserved. Different time/fairness slots and refreshed stats make these observations non-controlled; not measured claim latency or attributable speedup. No actual production claim executed by diagnostic script.
- Five activity samples 11:06:49–57: concurrent observed claims 0–1; max observed in-progress age 0.44 s, not completed-claim P95. No lock waits, cumulative deadlocks 386/temp_files 56574/temp_bytes 345913788700 unchanged. Exact hold counts 58910+58116 unchanged; 7/7 workers ready, API/Postgres/Nginx active, six listeners at 11:06:58. Cleanup P95 9544.5 ms (26 single-attempt critical_capacity limit-500 completed jobs since 10:36:05); still observational and below 15 s. Prior 23-sample P95 8756.7 ms, not a monotonic improvement.
- RAM available 3.8–4.0 GiB; swap almost full (376 KiB free at final check). `sar -W` five one-second samples zero swap-in/out; `sar -B` three one-second samples zero major faults and zero page scans. Visual encoder ~1.06 GiB swap, ~41 MiB current. No evidence of sustained swap thrashing from these short samples; retain swappiness 60, no swapoff/restart or memory limits. Continue measurement; actual completed-claim P95, staging capacity recovery and Rust/media evaluation remain open.

### Checkpoint 2026-12-04 11:09–11:12 ICT — eliminate irrelevant storage predicates

- Fixed-timestamp read-only EXPLAIN (04:10:38 UTC) with synthetic settings, same production statistics and actual canonical role allowlists: temporarily replaced only the storage capacity expression in the diagnostic process for roles without asset_store. Estimated total costs visual 297488.13 to 188032.37, video-heavy 1221.52 to 419.68, video-delivery 984.79 to 284.30. No actual claim executed. These are planner estimates, not completed latency or controlled production throughput.
- Implemented allowlist guard in TenantAwareJobClaimer._eligibility: omit the managed-storage predicate only if asset_store is absent from the actual allowed_job_types (which incorporates borrowed job types). Original predicate is always true for a non-asset_store job. No changes to fairness, SKIP LOCKED, policy, quotas, lease or storage admission for eligible asset_store jobs. Three capture-only unit tests passed, using existing interpreter dependencies; no test database or new environment. Deployment pending at this checkpoint.
- At 11:09:37: 28 cleanup samples P95 9886.3 ms, six listeners, no lock waits, deadlock/temp counters unchanged; 2913 stored staging objects associated with 9224 MB, unchanged. Existing health snapshot contains last_poll_at, not individual claim durations. Do not enable broad SQL logging of production payloads. Actual claim P95 and staging recovery still open.

### Deployment checkpoint 2026-12-04 11:15 ICT

- Commit a22d2564c1477835e4a528bf922c439c1e274db1 became current at 11:13:58; prior 7bfc3fa5775a53dff4641ea7879594ae014c91ec retained for rollback. Immutable production release built with --no-migrate --no-cleanup --no-restart; schema compatibility verified. Optional worker-5 and legacy Inventory V4.1 units were absent, nonfatal warnings; script exit 0.
- Three capture-only tests PASS in deployed release. Rolled only idle visual (PID 2093801), video-heavy (2093890), video-delivery (2094006) workers onto new release, all healthy and successfully polling. Four image workers and API intentionally left running; no restart of PostgreSQL, Nginx or visual encoder. At 11:15:04: seven workers ready, six listeners, no lock waits; zero new worker poll/startup failures, three notify connections. Held index job counts 58910+58116 unchanged; deadlock and temp counters unchanged. Cleanup P95 9855 ms across 33 samples. RAM available 3.7 GiB; swap free 319 MiB; disk free 9.3 GiB.
- Deployed release fixed-timestamp read-only EXPLAIN verified storage predicate absent for visual/video-heavy/video-delivery with estimated costs 188032.37/419.68/284.30; image retains predicate (1288909.32); SKIP LOCKED retained in all. No completed-claim latency P95 asserted. Staging recovery and Rust evaluation remain open. No test environment or test database created.

### Checkpoint 2026-12-04 11:21–11:27 ICT — production poll latency telemetry

- Added monotonic elapsed-time metrics to WorkerRuntime and WorkerHealthState, separated into claimed, empty and error outcomes; bounded process-local deque of 256 samples per outcome, nearest-rank P50/P95/max, lifetime sample counts. No additional database writes or SQL/payload logging. Four database-free unit tests PASS before and after release build. No new test database or environment. Worktree diff check passed; broad workspace verification reported unrelated CRLF warnings in other checkout's generated frontend files; those files were untouched.
- Commit cb399a9bfb44fc150cdd07668ad6091274c32bc0 became current at 11:25:35, previous a22d2564c1477835e4a528bf922c439c1e274db1 retained. Normal immutable production release built with --no-migrate --no-cleanup --no-restart, schema compatibility verified. Nonfatal warnings for absent optional worker-5 and legacy Inventory V4.1 units. Rolled seven idle workers sequentially; all new PIDs returned Ready and measured poll samples. API/Postgres/Nginx/encoder not restarted.
- At 11:27:16 production: 7/7 workers Ready, seven notification listeners, zero lock waits, no new deadlocks (386 cumulative), held jobs unchanged (58910+58116), encoder OpenVINO ready. Initial empty-poll sample counts and P95 ms: image-1 5/2821.35, image-2 5/3236.99, image-3 4/2963.98, image-4 3/3111.24, video-heavy 5/239.14, video-delivery 5/229.01, visual 5/380.53. One actual successful claim on image-3 measured 2352.9 ms; 32 empty and 1 claimed samples, no poll errors. Too few samples for stable per-role percentile; no baseline comparison of real poll duration claimed. Temp files 56574 to 56582 (+8), temp bytes 345913788700 to 345931434232 (+17645532), not attributed to a specific query. Cleanup P95 9801.7 ms (44 matching samples). RAM available 4.1 GiB, swap free 350 MiB, disk free 8.6 GiB.
- Staging read-only diagnosis: 2913 stored objects associated with 9224 MB; 2908 (~9212 MB) have both old completed and newer search_failed pipelines; all 2908 share storage content hash, have linked analysis and projection version/checksum, none have matching indexed version/checksum. Retryable ElasticsearchV3RequestError on failed pipelines; linked asset_index jobs terminal failed (2898 ElasticsearchV3RequestError, 10 lease_expired). No active jobs attached to incomplete pipeline IDs; direct asset jobs include 2214 visual_index_sync and 2185 search_index_sync all parked until 2099-01-01. No active analysis-linked jobs observed. Remaining five objects lack matching completed analysis/pipeline in this audit. Preserve staging protection and holds; no force deletion, state rewrite, or bulk retry. Next priority: investigate actual index provider recovery and optimize image-role storage admission query with existing semantics preserved. Rust evaluation remains open.

### Checkpoint 2026-12-04 11:29–11:35 ICT — staging reservation set membership

- Replaced only the correlated reservation EXISTS predicate with uncorrelated row-value `(tenant_id, entity_id) IN (SELECT pipeline.tenant_id, pipeline.id ...)`, preserving tenant and asset join, folder, staging class, stored/uploading/retry statuses, concurrency-accounted bypass, capacity sum and all other eligibility/locking/fairness semantics. Live information_schema confirms all four tuple-key columns NOT NULL. Read-only equivalence check using one materialized reservation-key set: 8408 comparisons (5816 reserved keys, 2592 unreserved pending/retry/processing asset_store job keys), zero mismatches. Earlier broad cross-join comparison reached 6s statement timeout and was canceled; no writes. Read-only fixed-time EXPLAIN using existing staging folder and synthetic threshold 1 GiB/90%: original cost 1293415.13 vs tuple 818305.27 (-36.73%), CASE variant 817874.66; retained simpler tuple variant. These are planner estimates, not measured latency. Production env file read outside authorized workspace was blocked; no attempt to bypass it. Eight database-free regression tests PASS before and after build.
- Commit b572db5edb1052ac77cf3e44e4f39b2f43ad3fc6 activated 11:33:21; previous cb399a9bfb44fc150cdd07668ad6091274c32bc0 retained. Standard production release --no-migrate --no-cleanup --no-restart, schema compatibility verified; nonfatal missing optional worker-5/legacy Inventory V4.1 warnings. Restarted only four idle image workers sequentially, all Ready at 11:34:28. Video/visual workers and API/PostgreSQL/Nginx/encoder retained their existing processes.
- Actual empty-poll P95 baseline at 11:32:21 per image worker: 4278.49/4235.85/5565.46/5256.53 ms, sample counts 31/32/30/29 (122 total). At 11:34:40 new processes P95 2990.10/5210.20/2464.56/1985.74 ms, 5/4/3/3 empty samples (15 total); one successful claim 5135.52 ms, zero errors. Not controlled or sufficient for a stable performance comparison; image-2 initial value worse, image admission still requires investigation. All seven workers Ready, seven listeners, zero lock waits, no new deadlocks, temp counters unchanged (56582 files / 345931434232 bytes), held jobs unchanged 58910+58116; cleanup P95 10516.9 ms over 50 matching samples. RAM available 4.0 GiB, swap free 366 MiB, disk free 7.9 GiB; release cleanup skipped to retain existing active-process dependencies.
- Elasticsearch local HTTP 200, cluster green (1 node, 4 active primary shards, 0 unassigned), four indexes green and search write alias present. Tenant search/pipeline enabled, not paused. Historical 2908 search_failed remain (72256 completed asset_index jobs, 2908 failed). Error-message category audit did not establish a specific root cause. Preserve held indexing jobs and all staging objects; no bulk retry, state changes or file deletion. Remaining: bounded provider recovery diagnosis, longer actual poll measurement, staging recovery, disk release housekeeping after process audit, Rust/media evaluation. No test database or new test environment created.

### Checkpoint 2026-12-04 11:35–11:39 ICT — release housekeeping and measured query audit

- Dry-run production cleanup with default 8h age found only releases 0132b777ef790fbef1f28dd693b5404cd658ba79 and 49fc6170b498bd56b614ea82c2b547faa3794c0a. Audited 195 processes (cwd/exe/root/cmdline/maps, no permission denials); neither candidate referenced. CAM systemd unit configuration audit found no explicit pinned release paths; backup override verified current-only. Applied existing cam-safe-disk-cleanup.sh at 11:36:32; two old immutable releases (~1486 MiB) removed, 447 rebuildable pip cache files purged (~176 MB); disk available 7.9 to 9.5 GiB, use 84 to 80%. Current b572db5ed and previous cb399a9bf unchanged; recent 7bfc3fa577, 9fa7aacd4, a22d2564c preserved, including API running from 7bfc3fa577. Two pre-existing process references to older paths absent from release directory listing (33f8790d, c120b253) observed, not cleanup targets; investigate separately, no restart forced. No journal, backup, user media or database cleanup.
- Bounded read-only candidate SELECT diagnostic with FOR UPDATE removed, actual existing folder, synthetic 1 GiB/90% threshold, EXPLAIN ANALYZE BUFFERS TIMING OFF: 1859.633 ms execution, 75.408 ms planning, 0 eligible rows, 2614 rows filtered; 4839 shared blocks read, including 3067 from assets sequential scan for capacity aggregate, reservation subplan 5816 rows built once via 2913 index-only pipeline lookups. Diagnostic does not claim or lock jobs; not worker P95. Assets 100% all-visible. Created concurrent candidate covering index ix_assets_storage_size_cover on assets(tenant_id,id) INCLUDE(size_bytes), valid/ready, 7320 kB. Recheck selected same sequential scan; 1948.410 ms, 4460 shared blocks read. Not a controlled timing comparison. No evidence of benefit; dropped candidate index concurrently and verified absent at 11:38:23. No persistent DB schema change from this experiment.
- All 2908 search_failed pipelines have exact generic 'bulk indexing failed for 1 item(s)' error (underlying reason not stored). Live V3 write-index mapping strict, expected base fields present and types match, 18 extra V3 fields; not proof of full document compatibility. Read-only _mget of 100 oldest failed asset IDs: 100 present, all tenant/asset identity and projection version match; checksum/full document equivalence not verified, not proof of successful latest projection. active_asset_analyses table empty. Do not mark complete, retry wholesale or delete staging. Investigate full canonical document comparison and active-analysis contract before recovery.
- At 11:39:08 7/7 workers ready, seven listeners, zero lock waits, no new deadlocks; 56584 temp files (+2), 345938045176 bytes (+6610944) since prior checkpoint, cause not established. Held jobs 58910+58116 unchanged; 54 cleanup samples P95 10303.5 ms. Image empty-poll P95 5001.97/5210.20/5277.81/4895.77 ms (28/28/25/25, 106 samples); claimed 3/2/2/2, zero poll errors. Against prior baseline, mixed results, no confirmed sustained speedup from reservation rewrite. Video-heavy/delivery/visual P95 479.24/361.85/776.32 ms, 37 empty samples each. RAM available 3.9 GiB, swap free 407 MiB, disk free 9.5 GiB. Remaining: deeper image claim admission optimization, staging correctness/recovery, memory trend and Rust/media evaluation. No new release, database or test environment created, no service restart.

### Checkpoint 2026-12-04 12:56–12:59 ICT — verified full failed-index census and bounded maintenance

- Current production release pointer d1d1042f5259b40b11e582b7e85b9a850044b3cc; previous 8de813d7c1fb80dbd03ebde5b2edeb9ae99a7a2e. Four image processes still PIDs 2144666/2144826/2144963/2145057, so transaction-local JIT optimization is NOT yet active in their runtime. Prior service-control request was blocked; no attempt to bypass. At 12:56:52 seven workers Ready, zero poll errors, API/PG/Nginx active, image empty-poll P95 4651.06/5228.06/4809.25/5201.32 ms (104/108/103/109 samples), RAM available 4115 MiB, swap free 288 MiB, disk 8.1 GiB.
- video_analysis_chunks exact row count 12551, prior estimated live/dead 52/165, relallvisible 2215/2475, no recorded analyze/vacuum. Bounded ordinary VACUUM (ANALYZE, SKIP_LOCKED, TRUNCATE FALSE, PARALLEL 0) executed on production at 12:57:30 with 20s statement timeout, 1s lock timeout, 5ms cost delay, cost limit 100, 32MB maintenance memory. Verified estimate 12551 live/0 dead, all-visible 2542/2542, last_analyze 12:57:32. No business-row deletion or disk reclamation claim. Zero lock waits. Cleanup 500-item critical-capacity P50 7358ms/P95 9964.6ms (19 single-attempt completions since 12:36), baseline 7878/10282ms (51 samples), observational only.
- Full read-only keyset census of 2908 search_failed pipelines/2908 unique assets, batches 100, completed in 19.87s. Used current production canonical build_search_index_document and SearchSourceIndexResolver with PostgreSQL read-only sessions and local Elasticsearch write-alias GET _mget (read only). All 2908 linked completed analyses have matching pipeline projection version and checksum; 2753 indexed documents found, all identity-matched, all differ exclusively in parent_id and ancestor_ids; 155 documents not found. No exact full matches, no other field discrepancies, no missing/extra fields on found documents. Oldest 20 and newest 100 separately confirmed the pattern (newest 87 hierarchy-only and 13 missing; all 87 indexed parent_id blank). No same-time/newer completed analysis or active job directly attached to any of these pipeline IDs in separate read-only query. Active-analysis table empty. These findings establish current document discrepancies, not original bulk error cause or sufficient proof to mark pipelines complete.
- Elasticsearch green, four active primary shards, zero unassigned. Hold counts 58910 search_index_sync + 58116 visual_index_sync unchanged. Preserve staging protection. Existing coverage repair creates direct asset_index jobs and attention recovery does not cover search_failed pipeline transitions; use a separately reviewed, bounded pipeline-aware recovery path before any write, verify actual canonical document and state transitions, no blind bulk retry or deletion. No new test DB/environment, release, worker restart or search mutation in this checkpoint.

### Checkpoint 2026-12-04 13:30–13:37 ICT — recovery receipts, safe release cleanup

- Live current pointer 705c8b1f7, previous d1d1042f5. Observed three search-failed-recovery-v1 jobs from production: one completed with matching pipeline projection checksum and exact full canonical ES document equality, two failed with generic bulk error and hierarchy-only discrepancies. Remaining search_failed 2907. No additional recovery jobs submitted in this checkpoint. Elasticsearch green, four primary shards and no unassigned; JVM heap 44% at 13:31, zero tripped breakers, container memory 1.006/1.5 GiB. OutOfMemoryError log token was JVM startup argument, not observed OOM; low-disk watermark log present, no current index write block. No original item-error cause established.
- Bounded VACUUM ANALYZE on rrugc_keyword_volumes and rrugc_scout_runs, verified estimated dead tuples 1747+738 to zero; no business-row deletion. Commit 009bf0936 strengthens standalone cleanup with fail-closed process reference audit (cwd/exe/root/cmdline/maps/fd) and same backend deploy lock. Six guard assertions and shell syntax passed. Default 8h dry-run found no candidates; explicit 2h minimum used because disk at 85%, after audit of 41 CAM service units (zero candidate pins). Protected current/previous and active process-referenced 7bfc3fa57 (1 PID), cb399a9bf (3 PIDs). Re-audited before each deletion. Removed only 9fa7aacd4, a22d2564c, b572db5ed and purged 443 rebuildable pip cache files. Available disk 7.4 to 9.7 GiB, usage 85 to 80%. No DB, media, backup, journal, swap or Docker deletion. Cleanup script executed directly from source on production; no backend release switch.
- Post-cleanup 13:35:25: 7/7 workers Ready, zero poll errors and lock waits, API/PostgreSQL/Nginx active, ES green. Image empty-poll P95 691.88/623.66/642.05/668.62 ms (213/215/216/221 samples, 865 total); claimed P95 543.81/977.69/992.08/552.62 ms (67 samples total). Held 58910+58116 unchanged; RAM available 4225 MiB, swap free 466 MiB. Current/previous unchanged.
- Commit 6e6623660 adds bounded whitelisted bulk-item status/type/caused_by diagnostics, no raw reason/document/ID logging, preserves retry semantics and status_code behavior. Existing HTTP MockTransport/mapping suite 14/14 PASS without database. Source commit only; not yet activated in worker runtime. No new test database/environment. Remaining: deploy diagnostics through authorized release/reload, bounded recovery with verified receipts, staging capacity and Rust evaluation.

### Checkpoint 2026-12-04 13:39–13:43 ICT — deploy sanitized bulk diagnostics

- Before deployment current 705c8b1f7, previous d1d1042f5, seven workers Ready, 983 empty image poll samples, per-worker P95 661.31/608.08/612.91/657.73 ms, 76 claimed samples, zero poll errors and lock waits. Cleanup 500-object single-attempt cohort: 57 samples, P50 5960ms/P95 8840.2ms (prior 51 samples 7878/10282ms), observational improvement. Staging stored: 2907 objects with both failed and completed pipelines 9208.58 MiB, 5 other objects 11.53 MiB. Recovery receipts unchanged: 1 completed verified, 2 failed.
- Immutable production release 447e1af74d3a373dc6b9d9b09070042b5b64ae4a activated 13:41:38 with --no-migrate --no-cleanup --no-restart. Schema compatibility verified; previous 705c8b1f7 retained. Nonfatal absent optional image-worker-5 and legacy inventory-v41 units. HTTP MockTransport/mapping suite 14/14 PASS from deployed release. Restarted four idle image workers sequentially; all verified Ready with database available. New PIDs 2187718/2187910/2188083/2188276. Bulk diagnostic path active in image runtime.
- At 13:43:11 seven workers Ready, no poll errors, zero lock waits, API/PG/Nginx active, Elasticsearch green/four primary shards/zero unassigned. Initial 22 empty image samples, P95 449.16/441.42/413.92/436.70ms, too few for sustained comparison. Disk 8.8 GiB free, RAM available 4243 MiB, swap free 534 MiB. Held index jobs unchanged 58910+58116.
- Preflight for the standard production configuration runner blocked because configuration is outside authorized workspace. No access bypass, new recovery submission, direct ES write, staging deletion or hold change. Remaining 2907 search_failed. Continue bounded recovery via authorized production access. No test database or new test environment created.

### Checkpoint 2026-12-04 13:47–13:53 ICT — single-document hierarchy lookup

- Before change current 447e1af74, seven Ready, zero poll errors/lock waits. All 2907 failed pipelines linked to one source containing 70675 live source rows and 20.02 MiB stored source_metadata. Pipeline single-document indexing was loading the complete parent map each time.
- Commit 83bb16411 adds opt-in bounded indexed parent lookup only in pipeline document handler. Preserves full-map path for other callers/bulk reindex, tenant/source/deleted filters, BFS ordering, missing ancestors, legacy OneDrive normalization and 128 cap. Rechecks expanded nodes in one statement; falls back to full-map traversal on concurrent hierarchy change. 12/12 database-free checks passed in source and deployed release. Source-venv execution as postgres was denied; no permission changes. Used standard production release and authorized read-only database comparison instead.
- Read-only REPEATABLE READ comparison on 100 existing failed-pipeline assets yielded zero full source detail mismatches. Five alternating paired fresh-resolver measurements on the same snapshot: median full map 1206.27ms vs point lookup 8.24ms, two vs four SQL statements, two ancestors each, complete parent map 70675 vs zero rows loaded into full-map cache. This is a narrow component benchmark, not end-to-end indexing latency.
- Release 83bb1641146cc4b703bfcbafe9e108ed34d426e8 activated 13:51:51 with no migrations, cleanup or automatic restarts. Previous 447e1af74 preserved. Four image workers restarted sequentially while idle; at 13:53:40 new PIDs 2195152/2195332/2195488/2195674, seven workers Ready, one active image job, zero poll errors/lock waits, API/PG/Nginx active, Elasticsearch green. Disk 8.1 GiB free, RAM available 4344 MiB. Nonfatal absent optional image-worker-5 and legacy inventory-v41 unit warnings. No test database/environment created. Recovery backlog still 2907; held index jobs 58910+58116 unchanged. No new recovery submission or staging deletion. Production configuration access restriction remains unresolved from prior checkpoint.

### Checkpoint 2026-12-04 13:56–13:59 ICT — converge worker releases and reclaim disk

- Current 83bb16411, previous 447e1af74. Read-only staging lookup for user-supplied Spy Bootleg Tee Drive folder ID returned no managed-storage object referencing that remote_folder_id directly. No Drive files modified or deleted.
- Cleanup analysis projection audit: 500 oldest stored staging objects matched 500 analysis rows, estimated full row 2.39 MiB vs required four-field composite 0.038 MiB. Three alternating paired read-only measurements of 100 individual queries on a shared REPEATABLE READ snapshot: full model median 91.09 ms vs four fields 58.80 ms, identical required values for all 100 objects. Narrow query benchmark only; no code change for this optimization in this checkpoint. Defer a new immutable release for this small change to avoid unnecessary disk churn.
- Verified older worker release cb399a9bf is an ancestor of 83bb16411 and reviewed intervening changes. Restarted idle video-heavy, visual and video-delivery workers individually, checking readiness, DB availability and zero active jobs before each restart. New PIDs 2198354/2198549/2198658. All seven processing workers on current release after prior image-worker activation.
- Hardened cleanup dry-run found cb399a9bf no longer referenced; 41 service units checked, zero explicit candidate pins. Applied standard production cleanup with 2h minimum age; removed only cb399a9bf (742 MiB) and 443 rebuildable pip cache files. Protected current/previous, 7bfc3fa57 still process-referenced, and recent releases. Disk free 8.1 to 9.0 GiB, usage 83 to 81 percent.
- Post-cleanup 13:59:10 ICT: seven workers Ready, zero poll errors/DB lock waits, one active image job; API/PG/Nginx active; Elasticsearch green, 4 primary shards, 0 unassigned. RAM available 4117 MiB, swap free 578 MiB. Remaining search_failed 2907; held 58910+58116 unchanged. No new release, database, test environment, schema change, staging deletion or recovery submission. Production configuration access restriction remains unresolved.

### Checkpoint 2026-12-04 14:08–14:12 ICT — storage cleanup projection and scheduler

- Before deploy: current 83bb16411, seven workers Ready, no poll errors/lock waits, 395 image empty samples, P95 502.93/676.21/774.54/653.60 ms; cleanup 82 single-attempt critical-capacity 500-object samples since 12:36, P50 5599.5/P95 8564.6 ms. Video analysis due backlog 6204 pending + 1 retry is subject to gemini/video provider processing_paused=true; tenant processing not paused, provider active 0/1. Preserve pause; do not initiate costly historical backlog processing as a performance change.
- Commit f15e128f1 combines four-column analysis lifecycle projection in cleanup (prior production paired benchmark median 91.09 to 58.80ms for 100 lookups) and short-circuit of irrelevant backlog query at pressure/critical capacity. Same cleanup decisions, priorities, intervals, limits and staging protections. Six database-free regression tests including subcase matrices passed in source and deployed release. Outer workspace verification reported unrelated CRLF warnings on tracked client dist assets; scoped nested worktree diff check clean; no changes to those unrelated files.
- Release f15e128f1f2801836151712566fb4b97a4f799ec activated 14:11:25 with schema compatibility verified, no migration, cleanup or automatic restart. Previous 83bb16411 retained. Optional absent image-worker-5 and legacy inventory unit warnings nonfatal. Four idle image workers individually restarted and verified Ready, PIDs 2208357/2208506/2208646/2208814. Three other processing workers still on prior release, no relevant behavior change required in this checkpoint. At 14:12:34 seven Ready, zero poll errors/lock waits, API/PG/Nginx active, Elasticsearch green, four primary shards, zero unassigned. Disk 8.1 GiB free, RAM available 4373 MiB. No completed post-rollout cleanup sample yet; no end-to-end improvement claim. Remaining 2907 search_failed; held index jobs 58910+58116 preserved. No recovery submissions, pause changes, staging deletions, test database or test environment.

### Checkpoint 2026-12-04 14:23–14:33 ICT — native ColorMatch packaging and indexing operator path

- Observed release d4d266d34 (combined cleanup pipeline existence checks), seven cleanup regression tests PASS from deployed release. Before this checkpoint's native work, 2907 failed pipelines, 2912 tracked staging objects totaling 9220.11 MiB; 2907 failed-linked. Read-only pressure-mode diagnostic with zero retention on 100 failed-linked objects: 79 skipped_active, 21 skipped_not_ready; all 5 other objects skipped_not_ready. This is deliberately permissive diagnostic, not production deletion authorization. No staging deletion.
- Recovered exact Rust V1 pilot from 8ef0be4b2 / f9df275d8; verified current ColorMatch source matches pilot base. Installed official Ubuntu rustc 1.75.0 plus libstd-rust-1.75 and libstd-rust-dev (3 new packages, zero upgrades/removals, 272 MB installed). Unexpected Ubuntu needrestart hook restarted 4 image, 3 other processing, inventory and Telegram Control services. Initial health check refused during startup; all seven Ready and inventory/Telegram Active by 14:27:06, zero expired leases/lock waits. No host reboot; pending kernel upgrade reported. Future package installs must explicitly suppress automatic needrestart restart behavior and review affected services.
- Built 347 KiB native library from exact source on existing production build host. Rust 3/3, parity 4/4, 48 mask cases, six designs x off/shadow/on exact. Kernel median 98.84 to 3.62ms (27.29x). Existing Python runtime Pillow 12.3.0, two paired synthetic full ColorMatch CPU samples per mode per 512px fixture: text 326.48 to 258.16ms, mixed 1683.27 to 1148.57ms, complex 3190.76 to 2016.60ms (20.9–36.8% reduction); exact output. Wall medians 341.30 to 262.45, 1691.00 to 1152.69, 3209.32 to 2019.26ms. Combined peak RSS 97800 KiB not per-mode. Still requires representative real artwork, p95, per-mode RAM, normal concurrency and reviewed shadow gate. Do not enable native on yet.
- Commit 046209257 adds Rust source, trusted adjacent library loader off/shadow/on, build from exact staged release with parity as pre-activation gate, excludes old binary/toolchain/target. Adds explicit production-only bounded recovery CLI with PostgreSQL read-only preview, transaction lock/timeouts, all-or-nothing apply, no raw error reason, 14/14 mocked recovery tests PASS. Read only nonsecret config flags in their authorized workspace: PROCESSING_JOBS_ENABLED and SEARCH_V3_ENABLED true, deterministic active analysis and sidecar false, CAM_NATIVE_COLOR_MODE unset.
- Read-only PostgreSQL + ES mget preview of 100 newest unattempted candidates (model settings using separately verified nonsecret flags, not official production runner): hierarchy-only mismatch pipeline 456b4638-5893-4170-b892-99b2671455bc; missing document pipeline 927be071-7f87-4abc-bc98-700d0895a144, tenant creative-assets-prod. Both eligible under preview. Official runner preflight remains hard-blocked by cross-workspace path /etc/creative-asset-manager/production.env. No permission bypass, no new recovery jobs or index writes. Obtain authorized joint production/config execution scope before running CLI preview and apply.
- Release 046209257f9ffd1a2595dd02fc599f5c3a2a7557 activated 14:32:30 (deployment exit 0, schema verified, no migrations, cleanup or auto restart). Native library recompiled as build step; parity 4/4 PASS, ABI 1, 347 KiB, sha256 19bdf3b7f3541b2be5dfc7e73f03d4a38bdeb1581b50c36c42f0898dd8d51b72. Mode off; CLI help verified. Previous d4d266d34 preserved. No further worker reload for off-only native path; 7 processing workers remain on d4d266d34 from package-hook restart. API not restarted. At 14:33:15 all seven Ready, no poll errors, no expired leases or lock waits; API/PG/Nginx/Inventory/Telegram Active; ES green, 4 primary shards, no unassigned. Disk 6.4 GiB free (87% used, watch capacity), RAM available 4226 MiB. Remaining 2907 search_failed; 58910+58116 parked untouched. No test database or new test environment.

### Checkpoint 2026-12-04 14:36–14:39 ICT — real artwork Rust comparison, capacity maintenance

- Current 046209257, previous d4d266d34, existing worker PIDs unchanged. No new release or service restart. Prior recovery runner authorization remains blocked; no attempt to bypass. Two previously reviewed candidate pipelines remain search_failed. Total 2907 failed, 1 prior recovery completed and 2 failed. Staging 2912 objects, 9220.11 MiB tracked; no staging deletion. Held 58910 search + 58116 visual unchanged.
- Two local RGBA native masters (1296x1214 and 1203x1307), each SHA-256 matched four saved production listing-image design receipts, used for read-only full thumbnail + ColorMatch comparison with deployed Pillow 12.3.0, Rust ABI 1. Three alternating samples per mode per design: exact full result including thumbnail bytes, dimensions and recommendations all 12 calls. CPU medians A 1484.23 to 1196.14 ms (19.4%), B 1143.08 to 952.53 ms (16.7%); wall medians A 1531.60 to 1199.18, B 1143.64 to 953.32 ms. Combined peak RSS 140072 KiB; not per-mode. Real data does not yet establish the 20% improvement gate; keep runtime off.
- Process-local prototype with fresh 8192-entry LRU wrappers for four pure color transforms, two alternating samples per mode per design: exact full results. CPU medians A Python 1572.84, Rust 1162.05, Python+cache 1361.55, Rust+cache 1103.84 ms; B 1152.87, 975.37, 1020.73, 837.63 ms respectively. Rust+cache vs Python+cache improvement 18.9%/17.9%. Combined peak RSS 147404 KiB, not per-mode. No runtime cache modification; need representative larger corpus, per-mode RSS and concurrency/tail evidence.
- Production disk maintenance: 41 CAM services inspected, zero explicit obsolete-release pins, hardened cleanup with 2h minimum age removed only unused 8de813d7c (742 MiB) and 443 rebuildable pip cache files; current/previous and live API release 7bfc3fa57 protected. Available disk 6.4 to 7.3 GiB, utilization 87 to 85 percent. At 14:39:39 seven workers Ready, one active image job, zero poll errors/expired leases/DB lock waits, API/PostgreSQL/Nginx/Inventory/Telegram Active, ES green, four primary shards/zero unassigned, RAM available 4202 MiB. No new test environment or database.
