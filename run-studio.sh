#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
export VNPACK_TOOLS_DIR="$ROOT"
BIN="$ROOT/vnpack-studio/target/release/vnpack-studio"
if [[ ! -x "$BIN" ]]; then
  echo "Building vnpack-studio release binary..."
  PATH="$HOME/.cargo/bin:$PATH" cargo build --release --manifest-path "$ROOT/vnpack-studio/Cargo.toml"
fi
exec "$BIN" "$@"
