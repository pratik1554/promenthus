#!/usr/bin/env bash
# Build everything, then start the Promenthus API server (Ubuntu / Linux).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

bash "$ROOT/scripts/build.sh"

echo "Starting Promenthus API on http://127.0.0.1:8300 ..."
cd "$ROOT/routing"
exec python3 -m promenthus.api "$@"
