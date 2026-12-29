#!/usr/bin/env bash
# Build the C core (gcc/clang + CMake + Ninja), run the C tests, and build the TypeScript UI.
# Target: Ubuntu 24.04 LTS (also works on any modern Linux with the same toolchain).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "[core] Configuring and building libpromenthus-core.so ..."
cmake -S "$ROOT" -B "$ROOT/build" -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build "$ROOT/build"

echo "[core] Running C tests ..."
ctest --test-dir "$ROOT/build" --output-on-failure

echo "[ui] Installing deps and compiling TypeScript ..."
cd "$ROOT/ui"
npm install
npm run build

echo "Build complete: $ROOT/build/libpromenthus-core.so, $ROOT/ui/dist/"
