#!/usr/bin/env bash
# Starts the Yonas AI Music Studio backend (FastAPI :8000) and frontend (Vite :5173).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"

command -v ffmpeg >/dev/null || { echo "ffmpeg is required: brew install ffmpeg"; exit 1; }

if [ ! -x "$ROOT/backend/.venv/bin/python" ]; then
  command -v uv >/dev/null || { echo "uv is required: brew install uv"; exit 1; }
  echo "Creating Python 3.12 environment…"
  uv venv --python 3.12 "$ROOT/backend/.venv"
  uv pip install --python "$ROOT/backend/.venv/bin/python" -r "$ROOT/backend/requirements.txt"
fi
[ -d "$ROOT/frontend/node_modules" ] || (cd "$ROOT/frontend" && npm install)

if [ -z "${ANTHROPIC_API_KEY:-}" ]; then
  echo "Note: ANTHROPIC_API_KEY is not set — the AI Producer panel will be offline (everything else works)."
fi

trap 'kill 0' EXIT
(cd "$ROOT/backend" && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000) &
(cd "$ROOT/frontend" && npm run dev -- --host 127.0.0.1 --port 5173) &
echo "Studio: http://127.0.0.1:5173"
wait
