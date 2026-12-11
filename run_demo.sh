#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

# Refresh dependencies when the pinned set changes, including existing MVP environments.
if [ ! -x .venv/bin/python ]; then
  if command -v uv >/dev/null 2>&1; then uv venv --python 3.11 .venv
  else python3 -m venv .venv
  fi
fi
if ! cmp -s requirements.lock .venv/installed.lock || [ ! -x .venv/bin/uvicorn ]; then
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python .venv/bin/python -r requirements.lock -e .
  else
    .venv/bin/python -m pip install -r requirements.lock -e .
  fi
  cp requirements.lock .venv/installed.lock
fi

PORT="${PORT:-8010}"
echo "Starting ZeroIllusion DEX Lab on http://127.0.0.1:${PORT} (API docs: http://127.0.0.1:${PORT}/docs)"
exec .venv/bin/uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port "${PORT}"
