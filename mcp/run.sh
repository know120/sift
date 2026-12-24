#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

if [ ! -d ".venv" ]; then
  echo "Creating Python virtual environment..." >&2
  python3 -m venv .venv >&2
  .venv/bin/pip install --upgrade pip >&2
  .venv/bin/pip install -r requirements.txt >&2
fi

exec .venv/bin/python mcp/server.py "$@"
