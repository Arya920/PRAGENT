#!/usr/bin/env bash
# Stops PRAgent. Saved data and credentials are kept; start again with ./start.sh.
set -euo pipefail
cd "$(dirname "$0")"
command -v docker >/dev/null 2>&1 || { echo "Docker is not installed, so PRAgent cannot be running in Docker." >&2; exit 1; }
docker compose stop || { echo "Could not stop PRAgent. Is Docker running?" >&2; exit 1; }
echo "PRAgent stopped. Your saved data is kept. Start it again with ./start.sh"
