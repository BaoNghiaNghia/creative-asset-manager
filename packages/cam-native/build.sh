#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
RUSTC="${RUSTC:-rustc}"
OUT="$ROOT/apps/api/app/modules/etsy_spy/_cam_native.so"
"$RUSTC" --edition=2021 --crate-type cdylib --crate-name cam_native -C opt-level=3 -C panic=unwind -C strip=symbols "$ROOT/packages/cam-native/src/lib.rs" -o "$OUT.tmp"
mv "$OUT.tmp" "$OUT"
