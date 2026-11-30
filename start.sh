#!/usr/bin/env bash
# One command to set up and run Bank Statement Agents on a Mac. Safe to run again.
#
#   ./start.sh      → checks tools, starts Postgres + web (Docker), installs the backend,
#                     downloads the local embedding model, makes the example statements,
#                     starts the API natively, and prints where to go.
#   ./stop.sh       → stops everything.
#
# The API runs natively (not in Docker) because Apple Vision OCR only works on macOS.
set -euo pipefail
cd "$(dirname "$0")"
ROOT=$(pwd)
LOG_DIR="$ROOT/data/logs"
PID_FILE="$ROOT/data/api.pid"
API=http://localhost:8080
mkdir -p "$LOG_DIR"

say()  { printf '\033[1m▸ %s\033[0m\n' "$*"; }
warn() { printf '\033[33m! %s\033[0m\n' "$*"; }
die()  { printf '\033[31m✗ %s\033[0m\n' "$*"; exit 1; }

# ---------------------------------------------------------------- 1. tools
say "Checking tools"
command -v docker >/dev/null || die "Docker is not installed (https://www.docker.com/products/docker-desktop/)"
docker info >/dev/null 2>&1 || die "Docker is installed but not running: start Docker Desktop and try again"
command -v uv >/dev/null || die "uv is not installed: curl -LsSf https://astral.sh/uv/install.sh | sh"
[[ "$(uname)" == "Darwin" ]] || warn "Not macOS: scanned PDFs need Apple Vision; set OCR_ENGINE=tesseract in .env"

# ---------------------------------------------------------------- 2. .env
if [[ ! -f .env ]]; then
  cp .env.example .env
  warn "Created .env from .env.example. Add your Groq key (LLM_API_KEY) for LLM features,"
  warn "or set CLOUD_LLM_DEFAULT=false to run fully offline (rules and templates only)."
fi
if ! grep -qE '^LLM_API_KEY=.+' .env; then
  warn "LLM_API_KEY is empty in .env: the app still works, without the cloud LLM"
fi

# ---------------------------------------------------------------- 3. database + web
say "Starting Postgres and the web UI (Docker)"
docker compose up -d --build db web >/dev/null
for _ in $(seq 1 40); do
  [[ "$(docker inspect -f '{{.State.Health.Status}}' bank-agents-db-1 2>/dev/null)" == healthy ]] && break
  sleep 1
done
[[ "$(docker inspect -f '{{.State.Health.Status}}' bank-agents-db-1)" == healthy ]] || die "Postgres did not become healthy (docker compose logs db)"

# ---------------------------------------------------------------- 4. backend
say "Installing the backend (uv sync)"
(cd backend && uv sync --all-groups --quiet)

say "Loading the local embedding model (first run downloads ~65 MB)"
(cd backend && uv run python -c "from app.retrieval.embed import get_embedder; get_embedder()" 2>/dev/null)

if ! ls data/demo/*.pdf >/dev/null 2>&1; then
  say "Making the example statements"
  (cd backend && uv run python scripts/make_examples.py >/dev/null)
fi

# ---------------------------------------------------------------- 5. API
if curl -sf "$API/health" -o /dev/null; then
  say "API already running on :8080"
else
  say "Starting the API on :8080 (log: data/logs/api.log)"
  cd backend
  nohup uv run uvicorn app.main:app --port 8080 </dev/null >"$LOG_DIR/api.log" 2>&1 &
  echo $! >"$PID_FILE"
  disown
  cd "$ROOT"
  for _ in $(seq 1 60); do
    curl -sf "$API/health" -o /dev/null && break
    sleep 1
  done
  curl -sf "$API/health" -o /dev/null || die "API did not start: see data/logs/api.log"
fi

HEALTH=$(curl -s "$API/health")
LLM_OK=$(printf '%s' "$HEALTH" | python3 -c 'import json,sys; print(json.load(sys.stdin)["llm"]["ok"])')
echo
say "Ready"
echo "  App:       http://localhost:5173"
echo "  API docs:  $API/docs"
echo "  Cloud LLM: $([[ "$LLM_OK" == True ]] && echo "available (Groq)" || echo "not available; rules and templates will be used")"
echo "  Stop with: ./stop.sh"
echo
echo "  Try: open the app → Upload → \"Statement with a typo\" → Try it → Review now."
