# CAM Rust Core V1 (pilot)

Status: source implementation and isolated tests only. No production config,
database schema, provider or queue changes. Production remains Python until a
reviewed release and controlled shadow/on rollout.

## Scope

Move only the 8-connected-component mask scan in Etsy ColorMatch readability
to Rust. Preserve exact traversal order of components, 3000-component cap,
shape acceptance tests, inclusive coordinates and all Python color policies.
The native kernel has no file, network, database, tenant, AI or provider access.
Maximum native input is 1,048,576 pixels; unsupported input falls back to Python.
The fixed output buffer holds 3000 records of five unsigned integers. The ABI
is versioned and the loader uses only the adjacent trusted build artifact.

A dependency-free Rust C ABI via Python ctypes was selected instead of PyO3
for this pilot: no Cargo registry, Python extension build dependency or new
service is required. The function contains narrowly scoped unsafe FFI pointer
conversion; only the bounded Python adapter calls it. This is not a claim
that arbitrary native-code crashes can be recovered in-process.

## Build, test and release

On a compatible Linux x86_64 build host with Rust 1.75+:
```bash
rustc --edition=2021 --test packages/cam-native/src/lib.rs -o /tmp/cam-native-test
/tmp/cam-native-test
bash packages/cam-native/build.sh
PYTHONPATH=apps/api python3 packages/cam-native/test_parity.py
```
Use the production-pinned Pillow version for release validation. Native library
and compiler/test caches are ignored by Git. Do not copy the compiler, test
dependencies or Cargo target into any production release. Verify the shared
library was built from the exact reviewed release source; do not accept an
arbitrary external library. Full CI, packaging and live shadow evidence are
required before activation. Never patch the immutable active release in place.

Feature flag CAM_NATIVE_COLOR_MODE:
- off (default): Python only; no library load.
- shadow: return Python results and compare the Rust result; mismatch logs only
  a bounded event name, no artwork or customer identifiers.
- on: native result when available; Python fallback on missing/mismatched ABI
  or rejected inputs. A native crash is not covered by this fallback.

Rollback: set mode off in reviewed service configuration and restart only
affected services through the normal deployment workflow. No migrations.
No artwork pixels, thresholds, color names, receipt or print-lock fields change.

## Database audit, 2026-12-04

Live read-only checks: 386 cumulative deadlocks, 56,572 temporary files,
322 GB cumulative temporary data (not disk occupation), 23 CAM connections.
processing_jobs: approx. 966,656 live rows, 61,359 dead rows, total 2027 MB.
source_assets: approx. 156,404 live rows, 31,114 dead rows, total 278 MB.
No blocked sessions at one snapshot. pg_stat_statements is not installed;
shared_preload_libraries empty, shared_buffers 128 MiB, work_mem 4 MiB.
Counters are cumulative, not rates; stats_reset was null.

Use scripts/cam-db-performance-audit.sql through a read-only PostgreSQL
connection. Before any index or config change, obtain representative query
plans, interval counters, lock order and connection-pool evidence. Do not
raise work_mem globally, drop indexes, vacuum full, or restart PostgreSQL
based on these totals. Enabling pg_stat_statements requires a separately
reviewed maintenance operation and restart if preload is not enabled.

## Remaining work

Native Master and placement QA, complete ColorMatch numerical kernels,
media transfer, worker consolidation, video and supervisor remain future
phases. Pillow getbbox and OpenCV/FFmpeg already use native code; measure
before replacing them. No speedup claim for the entire pipeline based on a
kernel-only benchmark.

## Local verification evidence

- Rust 1.75.0 unit tests: 3 passed.
- Standalone parity: 4 tests passed, including 48 random-mask cases and 6
  complete ColorMatch fixtures in off/shadow/on modes.
- Synthetic 768x768 mask, median of five calls: Python 116.78 ms, Rust 4.28 ms
  (27.27x kernel-only speedup; not end-to-end throughput).
- Existing V10, complex art, text ROI and readability V6 unit tests with
  production-pinned Pillow: 30 passed in shadow, 30 passed in on mode.
- Broader native-master/Drive integration suite not completed: isolated test
  environment lacks full API dependencies (FastAPI). Full CI not run.
- Compiled stripped shared library: approximately 347 KiB, libc/libgcc only.
- No production deployment, no service restart and no database mutation.

## Evidence-driven migration gate (2026-12-04)

Production 9fa7aacd4 has no Rust activation. The ColorMatch-related source
under the Etsy Spy, image orchestration and processing modules was unchanged
relative to the pilot base. Re-evaluate on every release rather than assuming
all Python code benefits from native migration.

The ingestion path in imagegen_drive._thumbnail uses Pillow and generates a
512px analysis image and 192px thumbnail. The worker/jobs thumbnail.py,
duplicate.py and exif.py files are empty placeholders, not migration targets.
Existing Pillow bounds/resize, OpenVINO, OpenCV, FFmpeg, hashlib and streaming
secure_image downloader must remain as-is unless a measured bottleneck
justifies change. Preserve secure downloader validation and tenant boundaries.

Synthetic full recommendation CPU median, three calls per mode, system Pillow
10.2.0, native ABI 1 (not a production-pinned benchmark):

| 512px fixture | Python ms | Rust kernel ms | Python cached ms | Rust + cache ms |
|---|---:|---:|---:|---:|
| Text | 308.68 | 228.43 | 270.04 | 198.14 |
| Mixed | 1659.29 | 1133.91 | 1345.90 | 840.38 |
| Complex | 3221.22 | 2106.70 | 2967.24 | 1673.02 |

All returned complete recommendation dictionaries matched. Cache prototype
uses per-call bounded 8192-entry LRU wrappers for four pure color transforms;
it is not deployed application code. Reproducible harness saved as
packages/cam-native/benchmark_colormatch.py (syntax verified; exact inline
experiment completed). Earlier 192/384/768px A/B samples demonstrated
16-31% lower CPU time; the extended 768px complex run timed out before a
result. No peak RSS or tail latency measured. Never use kernel-only 27.27x
as whole-pipeline acceleration. Do not run large benchmark matrices on VPS.

Suggested release gate: compare against optimized Python/native libraries,
production-pinned dependencies, representative real approved fixtures,
serial and normal concurrency, end-to-end p50/p95 and peak RSS. Require
identical business decisions and output, no regressions in alpha/placement,
at least 20% lower CPU or latency on the relevant workload (or material RAM
saving), no p95 degradation, bounded resources, full regression and rollback.
Keep feature flag off until gate and current-release integration pass.

DB observation: 23 sessions snapshot included active processing_jobs work;
claim_next_job calls recovery and terminalization routines every claim.
Review execution plans, claim/recovery frequency, indexes and locks first.
Existing queue_notify.py has a LISTEN/NOTIFY hint with bounded polling; verify
configuration before proposing a new dispatcher. No DB changes authorized
by these measurements. No new Rust module or runtime deployed in this review.
