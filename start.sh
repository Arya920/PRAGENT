#!/usr/bin/env bash
# Starts PRAgent with Docker and opens it in your browser. Stop it with ./stop.sh.
set -euo pipefail
cd "$(dirname "$0")"

fail() { printf '\n  %s\n\n' "$@" >&2; exit 1; }

command -v docker >/dev/null 2>&1 || fail "Docker is not installed. Install Docker Desktop (macOS) or Docker Engine (Linux) and run ./start.sh again. See INSTALL.md."
docker compose version >/dev/null 2>&1 || fail "This Docker installation has no 'docker compose'. Update Docker and run ./start.sh again."
docker info >/dev/null 2>&1 || fail "Docker is installed but not running (or you lack permission). Start Docker and run ./start.sh again."

PRAGENT_PORT=5000
if [ -f config.env ]; then
  value=$(grep -E '^[[:space:]]*PRAGENT_PORT[[:space:]]*=' config.env | tail -n 1 | cut -d= -f2- | sed -e 's/#.*$//' | tr -d "[:space:]\"'" || true)
  [ -n "$value" ] && PRAGENT_PORT=$value
fi
export PRAGENT_PORT
URL="http://localhost:${PRAGENT_PORT}/"

if [ -z "$(docker compose ps --status running -q pragent 2>/dev/null)" ]; then
  if (exec 3<>"/dev/tcp/127.0.0.1/${PRAGENT_PORT}") 2>/dev/null; then
    fail "Port ${PRAGENT_PORT} is already used by another program." \
         "Copy config.example.env to config.env, set PRAGENT_PORT to a free port (for example 5050), and run ./start.sh again."
  fi
fi

echo "Starting PRAgent (the first start builds the image and can take a few minutes)..."
docker compose up -d --build || fail "PRAgent could not start. Details: docker compose logs pragent"

echo "Waiting for PRAgent to answer on ${URL} ..."
ready=""
for _ in $(seq 1 60); do
  if curl -fs -o /dev/null "${URL}api/v1/health" 2>/dev/null || wget -q -O /dev/null "${URL}api/v1/health" 2>/dev/null; then
    ready=1; break
  fi
  sleep 2
done
[ -n "$ready" ] || fail "PRAgent started but is not answering yet. Check: docker compose logs pragent"

printf '\n  PRAgent is running at %s\n  It keeps running in the background. Stop it with ./stop.sh\n\n' "$URL"
if command -v open >/dev/null 2>&1; then open "$URL"
elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL" >/dev/null 2>&1 || true
fi
