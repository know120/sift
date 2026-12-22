#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

if [ ! -d ".venv" ]; then
  echo "Creating Python virtual environment..."
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt -r desktop/requirements.txt
elif ! .venv/bin/python -c "import PySide6" >/dev/null 2>&1; then
  echo "Installing desktop dependencies (PySide6) into .venv..."
  .venv/bin/pip install -r desktop/requirements.txt
fi

exec .venv/bin/python -m desktop "$@"
