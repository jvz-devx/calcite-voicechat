#!/usr/bin/env bash
# Fetches the pinned Calcite source, whose plugin SDK this plugin builds against.
set -euo pipefail
cd "$(dirname "$0")/.."
COMMIT=c8f4017abf2627450603f6d8cc4f64604e432aec
REPO="${CALCITE_REPO:-https://github.com/ellipog/calcite.git}"
if [ ! -d reference/calcite/.git ]; then
    mkdir -p reference/calcite
    git -C reference/calcite init -q
    git -C reference/calcite remote add origin "$REPO"
fi
if [ "$(git -C reference/calcite rev-parse HEAD 2>/dev/null || true)" != "$COMMIT" ]; then
    git -C reference/calcite fetch -q --depth 1 origin "$COMMIT"
    git -C reference/calcite checkout -q --detach "$COMMIT"
fi
echo "Calcite SDK at $COMMIT"
