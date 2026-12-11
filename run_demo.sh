#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

if [ ! -x ".venv/bin/python" ]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv .venv && uv pip install --python .venv/bin/python -e ".[dev]"
  else
    python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
  fi
fi

PORT="${PORT:-8010}"
echo "Starting ZeroIllusion DEX Lab on http://127.0.0.1:${PORT} (API docs: http://127.0.0.1:${PORT}/docs)"
exec .venv/bin/uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port "${PORT}"
