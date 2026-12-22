#!/usr/bin/env bash
# Builds the plugin for Linux x64 and packs it as dist/voicechat.calcite. With --tests it also packs
# dist/taunt.calcite, which tests/server.py uses.
# Needs `calx` on PATH, scripts/setup.sh run once, and CALCITE set to a calcite binary.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${CALCITE:=calcite}"

stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
mkdir -p dist

# pack ID SOURCE FILES...: the files go beside the library.
pack() {
    local id=$1 source=$2
    shift 2
    mkdir -p "$stage/$id/native"
    calx build --plugin --release --cpu x86-64-v2 "$source" -o "$stage/$id.so"
    cp "$stage/$id.so" "$stage/$id/native/linux-x64.so"
    cp "$@" "$stage/$id/"
    "$CALCITE" --pack-plugin "$stage/$id"
    mv "$stage/$id.calcite" "dist/$id.calcite"
    sha256sum "dist/$id.calcite"
}

pack voicechat voicechat.calx plugin.toml LICENSE
if [ "${1:-}" = --tests ]; then pack taunt tests/taunt/taunt.calx tests/taunt/plugin.toml; fi
