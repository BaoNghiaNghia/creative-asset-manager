#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd -P)"
RUSTC="${RUSTC:-rustc}"
# Preserve caller-relative compiler overrides before changing directory.
if [[ "$RUSTC" == */* && "$RUSTC" != /* ]]; then
  RUSTC="$(pwd -P)/$RUSTC"
fi
cd "$ROOT"
OUT="apps/api/app/modules/etsy_spy/_cam_native.so"
# Stable source argument and remapped checkout root keep release/PID paths
# out of the native binary. Retain the existing atomic installation step.
"$RUSTC" --edition=2021 --crate-type cdylib --crate-name cam_native -C opt-level=3 -C panic=unwind -C strip=symbols --remap-path-prefix "$ROOT=/cam-native-build" packages/cam-native/src/lib.rs -o "$OUT.tmp"
mv "$OUT.tmp" "$OUT"
