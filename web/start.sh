#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

if [ -x "$ROOT_DIR/.venv/bin/uvicorn" ]; then
  UVICORN="$ROOT_DIR/.venv/bin/uvicorn"
elif [ -x "$ROOT_DIR/../simul full auto/.venv/bin/uvicorn" ]; then
  UVICORN="$ROOT_DIR/../simul full auto/.venv/bin/uvicorn"
else
  UVICORN="uvicorn"
fi

echo "Starting BAQOOL Web Backend (http://127.0.0.1:8000)..."
"$UVICORN" web.backend.app:app --host 127.0.0.1 --port 8000 &
BACK_PID=$!

cleanup() {
  kill "$BACK_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "Starting BAQOOL Web Frontend (http://localhost:3000)..."
cd "$ROOT_DIR/web/frontend"
npx next start -p 3000 -H ::
