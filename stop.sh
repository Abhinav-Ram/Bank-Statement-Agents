#!/usr/bin/env bash
# Stop Bank Statement Agents: the native API and the Docker containers (data is kept).
set -uo pipefail
cd "$(dirname "$0")"

if [[ -f data/api.pid ]]; then
  pkill -P "$(cat data/api.pid)" 2>/dev/null   # uvicorn, started by `uv run`
  kill "$(cat data/api.pid)" 2>/dev/null
  rm -f data/api.pid
fi
pkill -f "uvicorn app.main:app --port 8080" 2>/dev/null && echo "▸ API stopped" || echo "▸ API was not running"
docker compose stop >/dev/null 2>&1 && echo "▸ Postgres and web stopped (data kept; ./start.sh to run again)"
